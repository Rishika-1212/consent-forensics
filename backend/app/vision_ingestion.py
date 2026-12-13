"""Evidence ingestion and UI extraction.

Pipeline per upload:
  1. Validate by magic bytes + size limits (2-6 PNG/JPEG/WebP <= 10 MB each, or one MP4 <= 30 MB / 45 s).
  2. MP4 only: OpenCV decodes at 2 FPS and drops consecutive near-duplicates (SSIM > 0.92).
  3. Normalize every frame with Pillow (EXIF orientation, RGB, metadata stripped, bounded size)
     into a canonical PNG and hash it with SHA-256 (the tamper-evident digest).
  4. Extract UI semantics with Gemini structured JSON output, validated through
     ``ScreenExtractionSchema``; on JSON/validation failure the model is asked to repair its
     own output (up to 2 attempts). Visual weight and contrast are measured from pixels,
     not taken from the model, so they are reproducible.
  5. If any frame cannot be extracted into a valid schema, the request fails with a structured
     502/503 error and no audit is written: there is no synthetic or heuristic substitute output.
"""

from __future__ import annotations

import asyncio
import colorsys
import hashlib
import io
import json
import logging
import math
import os
import re
import tempfile
import time
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from fastapi import UploadFile
from PIL import Image, ImageDraw, ImageFont, ImageOps
from pydantic import ValidationError

from .config import Settings, resolve_fonts
from .schemas import (
    ELEMENT_TYPES,
    BoundingBox,
    PriceLineItem,
    ScreenExtractionSchema,
    UIElementNode,
    ViolationFinding,
    VLMScreenExtraction,
    parse_inr,
)

log = logging.getLogger("consent_forensics.ingestion")

Image.MAX_IMAGE_PIXELS = 40_000_000
CHERRY_RED = (210, 4, 45)


# ----------------------------------------------------------------------------- errors


class IngestionError(Exception):
    def __init__(self, status_code: int, code: str, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.status_code, self.code, self.message, self.details = status_code, code, message, details


class ExtractionError(Exception):
    def __init__(self, screen_index: int, reason: str, *, transient: bool = False) -> None:
        super().__init__(f"screen {screen_index}: {reason}")
        self.screen_index, self.reason, self.transient = screen_index, reason, transient


class ExtractionUnavailableError(Exception):
    pass


# ----------------------------------------------------------------------------- frames


MediaKind = Literal["png", "jpeg", "webp", "mp4"]
_MP4_BRANDS = {b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1", b"M4V ", b"MSNV", b"dash", b"qt  "}


def sniff_media(head: bytes) -> MediaKind | None:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if len(head) >= 12 and head[4:8] == b"ftyp" and head[8:12] in _MP4_BRANDS:
        return "mp4"
    return None


@dataclass(slots=True)
class IngestedFrame:
    index: int
    filename: str
    source_sha256: str
    png_bytes: bytes
    sha256: str
    width: int
    height: int

    _rgb_cache: np.ndarray | None = None

    @property
    def rgb(self) -> np.ndarray:
        if self._rgb_cache is None:
            with Image.open(io.BytesIO(self.png_bytes)) as im:
                self._rgb_cache = np.asarray(im.convert("RGB"))
        return self._rgb_cache


@dataclass(slots=True)
class IngestResult:
    input_type: Literal["images", "video"]
    frames: list[IngestedFrame]


def canonical_png(image: Image.Image) -> bytes:
    """Encode pixels only (no ICC/EXIF/text chunks) so the digest depends on content alone."""
    clean = Image.frombytes("RGB", image.size, image.convert("RGB").tobytes())
    buf = io.BytesIO()
    clean.save(buf, format="PNG", compress_level=6)
    return buf.getvalue()


def normalize_image(image: Image.Image, max_edge: int) -> Image.Image:
    image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        canvas.alpha_composite(rgba)
        image = canvas
    image = image.convert("RGB")
    if max(image.size) > max_edge:
        image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    return image


def make_frame(index: int, filename: str, source_sha256: str, image: Image.Image, max_edge: int) -> IngestedFrame:
    normalized = normalize_image(image, max_edge)
    png = canonical_png(normalized)
    return IngestedFrame(
        index=index,
        filename=filename[:255],
        source_sha256=source_sha256,
        png_bytes=png,
        sha256=hashlib.sha256(png).hexdigest(),
        width=normalized.width,
        height=normalized.height,
    )


async def _read_limited(upload: UploadFile, limit: int) -> bytes:
    chunks, total = [], 0
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise IngestionError(
                413,
                "FILE_TOO_LARGE",
                f"{upload.filename or 'upload'} exceeds the {limit // (1024 * 1024)} MB limit.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _safe_name(name: str | None, fallback: str) -> str:
    name = os.path.basename(name or "") or fallback
    return re.sub(r"[^A-Za-z0-9._ -]", "_", name)[:200]


async def ingest_uploads(files: Sequence[UploadFile], settings: Settings) -> IngestResult:
    if not files:
        raise IngestionError(422, "NO_FILES", "Upload 2-6 screenshots or one MP4 screen recording.")
    if len(files) > settings.max_images:
        raise IngestionError(
            422, "TOO_MANY_FILES", f"Upload at most {settings.max_images} screenshots or a single MP4."
        )

    blobs: list[tuple[str, bytes, MediaKind]] = []
    for i, upload in enumerate(files):
        limit = max(settings.max_image_bytes, settings.max_video_bytes)
        data = await _read_limited(upload, limit)
        if not data:
            raise IngestionError(422, "EMPTY_FILE", f"{upload.filename or f'file {i + 1}'} is empty.")
        kind = sniff_media(data[:32])
        name = _safe_name(upload.filename, f"upload-{i + 1}")
        if kind is None:
            raise IngestionError(
                415,
                "UNSUPPORTED_MEDIA",
                f"{name} is not a PNG, JPEG, WebP or MP4 file (checked by file signature, not extension).",
            )
        if kind != "mp4" and len(data) > settings.max_image_bytes:
            raise IngestionError(413, "FILE_TOO_LARGE", f"{name} exceeds the 10 MB image limit.")
        blobs.append((name, data, kind))

    kinds = {k for _, _, k in blobs}
    if "mp4" in kinds:
        if len(blobs) != 1:
            raise IngestionError(422, "MIXED_INPUT", "Upload either 2-6 images or exactly one MP4, not both.")
        name, data, _ = blobs[0]
        frames = await asyncio.to_thread(_ingest_video, name, data, settings)
        return IngestResult(input_type="video", frames=frames)

    if len(blobs) < settings.min_images:
        raise IngestionError(
            422,
            "TOO_FEW_FILES",
            f"Upload at least {settings.min_images} sequential screenshots so the journey can be reconstructed.",
        )
    frames = await asyncio.to_thread(_ingest_images, blobs, settings)
    return IngestResult(input_type="images", frames=frames)


def _ingest_images(blobs: list[tuple[str, bytes, MediaKind]], settings: Settings) -> list[IngestedFrame]:
    import cv2

    raw_frames: list[IngestedFrame] = []
    for index, (name, data, _) in enumerate(blobs):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(data)) as im:
                    im.load()
                    raw_frames.append(make_frame(index, name, hashlib.sha256(data).hexdigest(), im, settings.frame_max_edge_px))
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise IngestionError(413, "IMAGE_TOO_LARGE", f"{name} has too many pixels to process safely.") from exc
        except (OSError, SyntaxError, ValueError) as exc:
            raise IngestionError(422, "CORRUPT_IMAGE", f"{name} could not be decoded: {exc}") from exc

    kept: list[IngestedFrame] = []
    seen_sha: set[str] = set()
    kept_thumbs: list[np.ndarray] = []
    # Screenshots are discrete user-chosen steps (often light-background UIs), so use a stricter near-identical SSIM floor than video frame sampling.
    img_dup_threshold = max(settings.ssim_dedupe_threshold, 0.985)
    for frame in raw_frames:
        if frame.sha256 in seen_sha:
            continue
        gray = cv2.cvtColor(frame.rgb, cv2.COLOR_RGB2GRAY)
        scale = 360.0 / max(1, gray.shape[1])
        thumb = cv2.resize(gray, (360, max(1, round(gray.shape[0] * scale))), interpolation=cv2.INTER_AREA)
        if any(prev.shape == thumb.shape and ssim(prev, thumb) > img_dup_threshold for prev in kept_thumbs):
            continue
        seen_sha.add(frame.sha256)
        kept_thumbs.append(thumb)
        frame.index = len(kept)
        kept.append(frame)

    if len(kept) < settings.min_images:
        raise IngestionError(
            400,
            "IDENTICAL_SCREENSHOTS",
            "Uploaded screenshots are identical. Please upload 2 to 6 different steps of a flow.",
        )
    return kept


# ----------------------------------------------------------------------------- video


def ssim(a: np.ndarray, b: np.ndarray) -> float:
    """Structural Similarity Index (Wang et al. 2004) on 8-bit grayscale, Gaussian window 11/1.5."""
    import cv2

    a = a.astype(np.float32)
    b = b.astype(np.float32)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    mu_a = cv2.GaussianBlur(a, (11, 11), 1.5)
    mu_b = cv2.GaussianBlur(b, (11, 11), 1.5)
    mu_a2, mu_b2, mu_ab = mu_a * mu_a, mu_b * mu_b, mu_a * mu_b
    sigma_a2 = cv2.GaussianBlur(a * a, (11, 11), 1.5) - mu_a2
    sigma_b2 = cv2.GaussianBlur(b * b, (11, 11), 1.5) - mu_b2
    sigma_ab = cv2.GaussianBlur(a * b, (11, 11), 1.5) - mu_ab
    num = (2 * mu_ab + c1) * (2 * sigma_ab + c2)
    den = (mu_a2 + mu_b2 + c1) * (sigma_a2 + sigma_b2 + c2)
    return float((num / den).mean())


def _ingest_video(name: str, data: bytes, settings: Settings) -> list[IngestedFrame]:
    import cv2

    source_sha = hashlib.sha256(data).hexdigest()
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
        tmp.write(data)
        path = tmp.name
    try:
        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            raise IngestionError(422, "CORRUPT_VIDEO", f"{name} could not be decoded as a video.")
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        count = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
        if fps <= 0 or fps > 240:
            fps = 30.0
        if count > 0 and count / fps > settings.max_video_seconds + 0.5:
            raise IngestionError(
                422, "VIDEO_TOO_LONG", f"{name} is {count / fps:.1f}s long; the limit is {settings.max_video_seconds:.0f}s."
            )
        step = 1.0 / settings.video_sample_fps
        next_t, idx = 0.0, 0
        sampled: list[tuple[float, np.ndarray]] = []
        while cap.grab():
            t = idx / fps
            if t > settings.max_video_seconds + 0.5:
                raise IngestionError(
                    422, "VIDEO_TOO_LONG", f"{name} exceeds the {settings.max_video_seconds:.0f}s limit."
                )
            if t + 1e-6 >= next_t:
                ok, frame = cap.retrieve()
                if ok and frame is not None:
                    sampled.append((t, frame))
                next_t += step
            idx += 1
        cap.release()
    finally:
        os.unlink(path)

    if not sampled:
        raise IngestionError(422, "CORRUPT_VIDEO", f"{name} contains no decodable frames.")

    kept: list[tuple[float, np.ndarray, float]] = []  # (t, bgr, 1 - ssim vs previous kept)
    prev_small: np.ndarray | None = None
    for t, frame in sampled:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        scale = 360.0 / gray.shape[1]
        small = cv2.resize(gray, (360, max(1, round(gray.shape[0] * scale))), interpolation=cv2.INTER_AREA)
        if prev_small is None:
            kept.append((t, frame, 1.0))
            prev_small = small
            continue
        score = ssim(prev_small, small)
        if score <= settings.ssim_dedupe_threshold:
            kept.append((t, frame, 1.0 - score))
            prev_small = small

    if len(kept) > settings.video_max_keyframes:
        middle = sorted(range(1, len(kept) - 1), key=lambda i: kept[i][2], reverse=True)
        keep = sorted({0, len(kept) - 1, *middle[: settings.video_max_keyframes - 2]})
        kept = [kept[i] for i in keep]
    if len(kept) < 2:
        raise IngestionError(
            422,
            "VIDEO_NOT_DISTINCT",
            "The recording shows fewer than 2 distinct screens after de-duplication (SSIM > "
            f"{settings.ssim_dedupe_threshold}). Record the full journey or upload screenshots.",
        )
    stem = os.path.splitext(name)[0]
    log.info(
        "ingest.video_sampled",
        extra={"sampled": len(sampled), "keyframes": len(kept), "fps": fps, "source": name},
    )
    return [
        make_frame(
            i,
            f"{stem}@{t:05.1f}s.png",
            source_sha,
            Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)),
            settings.frame_max_edge_px,
        )
        for i, (t, frame, _) in enumerate(kept)
    ]


# ----------------------------------------------------------------------------- pixel measurements


def _linear(channel: np.ndarray) -> np.ndarray:
    c = channel / 255.0
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def relative_luminance(rgb: np.ndarray) -> np.ndarray:
    rgb = rgb.astype(np.float64)
    return 0.2126 * _linear(rgb[..., 0]) + 0.7152 * _linear(rgb[..., 1]) + 0.0722 * _linear(rgb[..., 2])


def page_background(rgb: np.ndarray) -> np.ndarray:
    h, w = rgb.shape[:2]
    band = max(2, min(h, w) // 50)
    border = np.concatenate(
        [rgb[:, :band].reshape(-1, 3), rgb[:, -band:].reshape(-1, 3), rgb[h // 2 : h // 2 + band].reshape(-1, 3)]
    )
    return np.median(border, axis=0)


def measure_element(rgb: np.ndarray, bbox: BoundingBox, background: np.ndarray | None = None) -> tuple[float, float]:
    """Return (visual_weight 0-1, WCAG contrast ratio 1-21) measured from the pixels in ``bbox``."""
    h, w = rgb.shape[:2]
    x0, y0, x1, y1 = bbox.to_pixels(w, h)
    x0, y0 = max(0, min(x0, w - 1)), max(0, min(y0, h - 1))
    x1, y1 = max(x0 + 1, min(x1, w)), max(y0 + 1, min(y1, h))
    region = rgb[y0:y1, x0:x1].reshape(-1, 3)
    lum = relative_luminance(region)
    # Background = dominant luminance; foreground = pixels that differ from it by a WCAG ratio > 1.15.
    # Robust for sparse text (short label on a wide button) where plain percentiles fail.
    dominant = float(np.median(lum))
    ratio_to_bg = (np.maximum(lum, dominant) + 0.05) / (np.minimum(lum, dominant) + 0.05)
    fg_mask = ratio_to_bg > 1.15
    if fg_mask.mean() < 0.003:
        contrast = 1.0
    else:
        fg = lum[fg_mask]
        brighter = float((fg > dominant).mean()) >= 0.5
        text_l = float(np.percentile(fg, 90 if brighter else 10))
        contrast = (max(text_l, dominant) + 0.05) / (min(text_l, dominant) + 0.05)
    contrast = float(min(21.0, max(1.0, contrast)))

    bg = page_background(rgb) if background is None else background
    fill = np.median(region, axis=0)
    fill_delta = float(np.linalg.norm(fill - bg) / 441.67)
    sat = colorsys.rgb_to_hsv(*(fill / 255.0))[1]
    area = (bbox.width * bbox.height) / 1_000_000.0
    weight = 0.5 * min(1.0, math.sqrt(area) / 0.3) + 0.35 * min(1.0, fill_delta / 0.6) + 0.15 * sat
    return round(min(1.0, max(0.0, weight)), 4), round(contrast, 2)


def box2d_to_bbox(box: Sequence[float]) -> BoundingBox | None:
    """Convert Gemini [ymin, xmin, ymax, xmax] (0-1000) to BoundingBox, repairing order/range."""
    if len(box) != 4:
        return None
    ymin, xmin, ymax, xmax = (min(1000.0, max(0.0, float(v))) for v in box)
    ymin, ymax = sorted((ymin, ymax))
    xmin, xmax = sorted((xmin, xmax))
    if xmax - xmin < 1 or ymax - ymin < 1:
        return None
    return BoundingBox(x=xmin, y=ymin, width=xmax - xmin, height=ymax - ymin)


# ----------------------------------------------------------------------------- VLM repair helpers

_TYPE_SYNONYMS = {
    "button": None,
    "cta": None,
    "primary_button": "primary_accept_cta",
    "primary_cta": "primary_accept_cta",
    "accept_button": "primary_accept_cta",
    "secondary_button": "secondary_decline_control",
    "decline_button": "secondary_decline_control",
    "cancel_button": "secondary_decline_control",
    "link": "text_link",
    "hyperlink": "text_link",
    "switch": "toggle",
    "radio_button": "radio",
    "check_box": "checkbox",
    "price": "price_text",
    "fee": "fee_line",
    "timer": "urgency_timer",
    "countdown": "urgency_timer",
    "consent": "consent_request",
    "permission": "consent_request",
    "title": "heading",
    "label": "text",
    "paragraph": "text",
    "instruction": "instruction_step",
    "step": "instruction_step",
}
_DECLINE_WORDS = re.compile(
    r"(cancel|no,?\s*thanks|not\s+now|skip|decline|reject|maybe\s+later|unsubscribe|revoke|remove|opt[\s-]?out|"
    r"don'?t|leave|end\s+membership|download\s+(the\s+)?(revocation|cancellation)\s+form)",
    re.IGNORECASE,
)
_ACCEPT_WORDS = re.compile(
    r"\b(pay|continue|proceed|subscribe|start|activate|accept|agree|allow|authori[sz]e|confirm|get|claim|keep|"
    r"buy|place\s+order|add|upgrade|join|yes|ok|done|submit|go\s+back|stay|enable)\b",
    re.IGNORECASE,
)


def _infer_button_type(label: str) -> str:
    if _DECLINE_WORDS.search(label):
        return "secondary_decline_control"
    if _ACCEPT_WORDS.search(label):
        return "primary_accept_cta"
    return "other"


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "yes", "1", "checked", "on", "selected"}


def coerce_vlm_payload(data: Any) -> dict[str, Any]:
    """Deterministic first-pass repair of common VLM schema slips before validation."""
    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
        data = data[0]
    if not isinstance(data, dict):
        raise ValueError("top-level JSON must be an object")
    out: dict[str, Any] = {"screen_label": str(data.get("screen_label") or "").strip()[:160]}
    elements = []
    for raw in data.get("elements") or []:
        if not isinstance(raw, dict):
            continue
        label = str(raw.get("label") or raw.get("text") or "").strip()
        etype = str(raw.get("element_type") or raw.get("type") or "other").strip().lower().replace(" ", "_").replace("-", "_")
        if etype not in ELEMENT_TYPES:
            mapped = _TYPE_SYNONYMS.get(etype, "other")
            etype = _infer_button_type(label) if mapped is None else mapped
        box = raw.get("box_2d") or raw.get("bbox") or raw.get("box")
        if isinstance(box, dict):
            if {"x", "y", "width", "height"} <= box.keys():
                box = [box["y"], box["x"], box["y"] + box["height"], box["x"] + box["width"]]
            elif {"ymin", "xmin", "ymax", "xmax"} <= box.keys():
                box = [box["ymin"], box["xmin"], box["ymax"], box["xmax"]]
        if not isinstance(box, list | tuple) or len(box) != 4:
            continue
        try:
            box = [int(round(float(v))) for v in box]
        except (TypeError, ValueError):
            continue
        elements.append(
            {
                "element_type": etype,
                "label": label or "(unlabelled)",
                "is_pre_ticked": _truthy(raw.get("is_pre_ticked", False)),
                "box_2d": box,
            }
        )
    out["elements"] = elements[:120]
    items = []
    for raw in data.get("line_items") or []:
        if not isinstance(raw, dict):
            continue
        amount = raw.get("amount_inr")
        if isinstance(amount, str) and amount.strip().lower() in {"free", "₹0", "0"}:
            amount = 0.0
        amount = parse_inr(amount)
        label = str(raw.get("label") or "").strip()
        if amount is None or not label:
            continue
        items.append({"label": label[:160], "amount_inr": amount, "is_hidden_or_added": _truthy(raw.get("is_hidden_or_added", False))})
    out["line_items"] = items[:80]
    out["step_total_inr"] = parse_inr(data.get("step_total_inr"))
    return out


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL)
    return text


def build_screen(frame: IngestedFrame, wire: VLMScreenExtraction) -> ScreenExtractionSchema:
    rgb = frame.rgb
    bg = page_background(rgb)
    elements = []
    for el in wire.elements:
        bbox = box2d_to_bbox(el.box_2d)
        if bbox is None:
            continue
        weight, contrast = measure_element(rgb, bbox, bg)
        elements.append(
            UIElementNode(
                id=f"s{frame.index}_e{len(elements)}",
                element_type=el.element_type,
                label=(el.label.strip() or "(unlabelled)")[:300],
                is_pre_ticked=bool(el.is_pre_ticked),
                visual_weight=weight,
                contrast_ratio=contrast,
                bbox=bbox,
            )
        )
    total = wire.step_total_inr if wire.step_total_inr is not None and wire.step_total_inr >= 0 else None
    return ScreenExtractionSchema(
        screen_index=frame.index,
        screen_label=(wire.screen_label.strip() or f"Screen {frame.index + 1}")[:160],
        sha256_hash=frame.sha256,
        width_px=frame.width,
        height_px=frame.height,
        elements=elements,
        line_items=[
            PriceLineItem(label=li.label[:160], amount_inr=li.amount_inr, is_hidden_or_added=bool(li.is_hidden_or_added))
            for li in wire.line_items
        ],
        step_total_inr=total,
    )


def parse_vlm_output(frame: IngestedFrame, raw_text: str) -> ScreenExtractionSchema:
    """JSON -> deterministic coercion -> wire schema -> ScreenExtractionSchema. Raises on failure."""
    data = json.loads(_strip_fences(raw_text))
    wire = VLMScreenExtraction.model_validate(coerce_vlm_payload(data))
    return build_screen(frame, wire)


def _error_digest(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()[:12]
        )
    return f"{type(exc).__name__}: {exc}"[:800]


def _inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].split("/")[-1]])
            return {k: walk(v) for k, v in node.items() if k not in ("$defs", "title")}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


VLM_SYSTEM_PROMPT = """You are a forensic UI analyst preparing evidence for Indian consumer-protection complaints \
(CCPA Dark Patterns Guidelines 2023, DPDP Act 2023). You receive ONE mobile or web screenshot from a sequential \
journey (checkout, loan, subscription or cancellation). Return JSON only, matching the response schema exactly.

Extraction rules:
- Include every interactive control (buttons, links, checkboxes, toggles, radio options, close icons), every price, \
fee or total row, every consent/permission/auto-debit prompt, urgency timers or scarcity claims, and numbered or \
procedural instructions. Skip the OS status bar, logos and decorative images.
- box_2d = [ymin, xmin, ymax, xmax] as integers normalized to 0-1000 over the full image. Boxes must tightly enclose \
the element (the whole button, not just its text).
- element_type:
  primary_accept_cta = control that advances what the platform wants (Pay, Continue, Subscribe, Keep my benefits, \
Authorise, Claim offer, Go back);
  secondary_decline_control = control that refuses, cancels, opts out or continues a cancellation (Cancel, No thanks, \
Skip, Continue to cancel, Revoke, Remove);
  mandatory_consent = a pre-selected or required add-on/consent/permission the user cannot decline;
  consent_request = a consent or permission prompt that can be declined;
  fee_line = a fee, charge, donation, tip, insurance or surcharge row; price_text = any other price or total row;
  urgency_timer = countdown or scarcity/popularity claim; instruction_step = numbered/procedural instruction;
  checkbox, toggle, radio, text_link, banner, close_button, input_field, heading, text, other as named.
- is_pre_ticked = true only if the control is visibly selected/ON when the screen is shown.
- label = the exact visible text (do not translate; keep Hindi in Devanagari). Include the rupee amount when shown.
- line_items: every priced row. amount_inr is a number (₹1,499 -> 1499; 'FREE' -> 0; discounts negative). \
is_hidden_or_added = true when the consumer did not choose it themselves: pre-selected add-ons, donations, insurance, \
tips, and handling/platform/convenience/packaging/small-cart/surcharge fees.
- step_total_inr = the payable total on this screen (To pay / Total / Grand total / amount on the Pay button), \
or null if the screen shows no total.
- screen_label = a short name for the screen (e.g. 'Cart', 'Bill details', 'Cancel membership')."""


class GeminiExtractor:
    """Gemini structured-output extractor with schema-repair retries."""

    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        from google import genai
        from google.genai import types

        self._types = types
        self._settings = settings
        self._model = settings.gemini_model
        self._client = client or genai.Client(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]
        self._schema = _inline_refs(VLMScreenExtraction.model_json_schema())
        self.engine_id = f"gemini:{self._model}"

    def _config(self) -> Any:
        t = self._types
        kwargs: dict[str, Any] = {
            "system_instruction": VLM_SYSTEM_PROMPT,
            "temperature": 0.0,
            "response_mime_type": "application/json",
            "response_json_schema": self._schema,
        }
        if "media_resolution" in t.GenerateContentConfig.model_fields:
            kwargs["media_resolution"] = t.MediaResolution.MEDIA_RESOLUTION_HIGH
        return t.GenerateContentConfig(**kwargs)

    async def _generate(self, frame_index: int, contents: list[Any]) -> str:
        from google.genai import errors as genai_errors

        attempts = self._settings.vlm_transport_retries + 1
        for attempt in range(attempts):
            try:
                response = await asyncio.wait_for(
                    self._client.aio.models.generate_content(model=self._model, contents=contents, config=self._config()),
                    timeout=self._settings.gemini_timeout_seconds,
                )
                text = getattr(response, "text", None)
                if not text:
                    raise ExtractionError(frame_index, "empty response from vision model")
                return text
            except (TimeoutError, genai_errors.APIError) as exc:
                code = getattr(exc, "code", None)
                retryable = isinstance(exc, TimeoutError) or code in (408, 429, 500, 502, 503, 504)
                if not retryable or attempt == attempts - 1:
                    raise ExtractionError(frame_index, f"vision model call failed: {_error_digest(exc)}", transient=retryable) from exc
                delay = 1.5 * (2**attempt)
                log.warning("vlm.transport_retry", extra={"screen": frame_index, "attempt": attempt + 1, "code": code, "delay_s": delay})
                await asyncio.sleep(delay)
        raise ExtractionError(frame_index, "vision model unavailable", transient=True)  # pragma: no cover

    async def extract(self, frame: IngestedFrame, total_frames: int) -> ScreenExtractionSchema:
        t = self._types
        user_text = (
            f"Screenshot {frame.index + 1} of {total_frames} in the journey "
            f"({frame.width}x{frame.height}px). Extract it per the rules."
        )
        contents: list[Any] = [
            t.Content(role="user", parts=[t.Part.from_bytes(data=frame.png_bytes, mime_type="image/png"), t.Part.from_text(text=user_text)])
        ]
        last_error = "no attempt made"
        for attempt in range(self._settings.vlm_repair_attempts + 1):
            started = time.perf_counter()
            raw = await self._generate(frame.index, contents)
            try:
                screen = parse_vlm_output(frame, raw)
                log.info(
                    "vlm.extracted",
                    extra={
                        "screen": frame.index,
                        "attempt": attempt + 1,
                        "elements": len(screen.elements),
                        "line_items": len(screen.line_items),
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    },
                )
                return screen
            except (json.JSONDecodeError, ValidationError, ValueError) as exc:
                last_error = _error_digest(exc)
                log.warning("vlm.schema_repair", extra={"screen": frame.index, "attempt": attempt + 1, "error": last_error})
                contents = contents + [
                    t.Content(role="model", parts=[t.Part.from_text(text=raw[:20000])]),
                    t.Content(
                        role="user",
                        parts=[
                            t.Part.from_text(
                                text=(
                                    "Your previous JSON failed validation against the response schema:\n"
                                    f"{last_error}\nReturn the complete corrected JSON object only."
                                )
                            )
                        ],
                    ),
                ]
        raise ExtractionError(frame.index, f"output failed schema validation after repair attempts: {last_error}")


# ----------------------------------------------------------------------------- orchestration


class ExtractionService:
    """Runs Gemini extraction per frame with bounded concurrency. Any frame failure aborts the audit."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self.gemini: GeminiExtractor | None = GeminiExtractor(settings) if settings.gemini_enabled else None

    @property
    def available(self) -> bool:
        return self.gemini is not None

    @property
    def primary_engine(self) -> str | None:
        return self.gemini.engine_id if self.gemini else None

    async def extract_all(self, frames: list[IngestedFrame]) -> tuple[list[ScreenExtractionSchema], str]:
        if self.gemini is None:
            raise ExtractionUnavailableError(
                "Live analysis needs a vision model: set GEMINI_API_KEY. The reference case studies remain available."
            )
        gemini = self.gemini
        semaphore = asyncio.Semaphore(max(1, self._settings.vlm_max_concurrency))

        async def one(frame: IngestedFrame) -> ScreenExtractionSchema:
            async with semaphore:
                return await gemini.extract(frame, len(frames))

        screens = await asyncio.gather(*(one(f) for f in frames))
        return list(screens), gemini.engine_id


# ----------------------------------------------------------------------------- annotation


def _font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    fonts = resolve_fonts()
    return ImageFont.truetype(str(fonts.sans_bold if bold else fonts.sans), size)


def render_annotated_png(png_bytes: bytes, findings: list[tuple[int, ViolationFinding]]) -> bytes:
    """Draw cherry-red evidence boxes + 'V# · Cl.#' tags. ``findings`` = [(ordinal, finding)]."""
    with Image.open(io.BytesIO(png_bytes)) as im:
        image = im.convert("RGB")
    draw = ImageDraw.Draw(image)
    w, h = image.size
    stroke = max(3, round(w / 240))
    font = _font(max(14, round(w / 40)))
    placed: list[tuple[int, int, int, int]] = []
    for ordinal, finding in findings:
        if finding.bbox is None:
            continue
        x0, y0, x1, y1 = finding.bbox.to_pixels(w, h)
        pad = stroke * 2
        x0, y0, x1, y1 = max(0, x0 - pad), max(0, y0 - pad), min(w - 1, x1 + pad), min(h - 1, y1 + pad)
        draw.rectangle((x0, y0, x1, y1), outline=CHERRY_RED, width=stroke)
        tag = f"V{ordinal} · Cl.{finding.clause_id}"
        tb = draw.textbbox((0, 0), tag, font=font)
        tw, th = tb[2] - tb[0] + 2 * stroke, tb[3] - tb[1] + 2 * stroke
        ty = y0 - th if y0 - th >= 0 else min(h - th, y1)
        tx = min(max(0, x0), w - tw)
        while any(tx < px1 and tx + tw > px0 and ty < py1 and ty + th > py0 for px0, py0, px1, py1 in placed):
            tx += tw + stroke
            if tx + tw > w:
                tx, ty = 0, ty + th + stroke
        placed.append((tx, ty, tx + tw, ty + th))
        draw.rectangle((tx, ty, tx + tw, ty + th), fill=CHERRY_RED)
        draw.text((tx + stroke - tb[0], ty + stroke - tb[1]), tag, font=font, fill=(255, 255, 255))
    buf = io.BytesIO()
    image.save(buf, format="PNG", compress_level=6)
    return buf.getvalue()
