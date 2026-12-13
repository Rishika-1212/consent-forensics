"""End-to-end and unit tests for the Consent-Forensics API.

Run from ``backend/``:  python -m pytest -q
No network or API keys are needed: storage falls back to memory and the Gemini client is
replaced by a fake that speaks the same structured-output contract.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
for key in ("SUPABASE_URL", "SUPABASE_SECRET_KEY", "SUPABASE_SERVICE_ROLE_KEY", "GEMINI_API_KEY"):
    os.environ[key] = ""
os.environ["APP_ENV"] = "test"
os.environ["LOG_LEVEL"] = "WARNING"

from fastapi.testclient import TestClient  # noqa: E402

import app  # noqa: E402,F401  (bootstraps sys.path for shared/ and ai_pipeline/)
from ai_pipeline.adaption_client import format_inr  # noqa: E402
from shared.ccpa_clauses import DPDP_SECTION_6_4, canonical_ccpa_citation  # noqa: E402
import httpx  # noqa: E402
from app.config import Settings  # noqa: E402
from app.dossier_pdf import hindi_markup  # noqa: E402
from app.graph_engine import analyze as analyze_graph  # noqa: E402
from app.main import app  # noqa: E402
from app.presets_seeder import PRESETS_BY_ID, render_preset  # noqa: E402
from app.schemas import AuditResponseSchema, ScreenExtractionSchema  # noqa: E402
from app.storage import audit_to_rows, canonical_audit_digest, rows_to_audit  # noqa: E402
from app.vision_ingestion import (  # noqa: E402
    ExtractionError,
    ExtractionService,
    GeminiExtractor,
    _ingest_video,
    coerce_vlm_payload,
    sniff_media,
)

# ----------------------------------------------------------------------------- fakes


def _wire(screen: ScreenExtractionSchema) -> dict:
    """Ground-truth extraction expressed in Gemini's native wire format (box_2d = ymin,xmin,ymax,xmax)."""
    return {
        "screen_label": screen.screen_label,
        "elements": [
            {
                "element_type": e.element_type,
                "label": e.label,
                "is_pre_ticked": e.is_pre_ticked,
                "box_2d": [
                    round(e.bbox.y),
                    round(e.bbox.x),
                    round(e.bbox.y + e.bbox.height),
                    round(e.bbox.x + e.bbox.width),
                ],
            }
            for e in screen.elements
        ],
        "line_items": [li.model_dump() for li in screen.line_items],
        "step_total_inr": screen.step_total_inr,
    }


class FakeGenai:
    """Mimics ``client.aio.models.generate_content`` returning structured JSON text."""

    def __init__(self, truth_by_sha: dict[str, dict], malformed_first: int = 0, always_malformed: bool = False):
        self.truth = truth_by_sha
        self.malformed_first = malformed_first
        self.always_malformed = always_malformed
        self.calls = 0
        self.aio = SimpleNamespace(models=SimpleNamespace(generate_content=self.generate_content))

    async def generate_content(self, model: str, contents: list, config: object) -> SimpleNamespace:
        self.calls += 1
        assert config.response_mime_type == "application/json"
        assert "properties" in config.response_json_schema
        image = contents[0].parts[0].inline_data.data
        sha = hashlib.sha256(image).hexdigest()
        if self.always_malformed or self.calls <= self.malformed_first:
            return SimpleNamespace(text='{"screen_label": "x", "elements": [{"label": 5}], "line_items": "oops"')
        return SimpleNamespace(text=json.dumps(self.truth[sha]))


def _install_fake(client: TestClient, fake: FakeGenai) -> None:
    keyed = Settings(
        gemini_api_key="test-key",
        vlm_max_concurrency=2,
        adaption_base_url="https://adaption.test/v1",
        adaption_api_key="test-adaption-key",
        adaption_model_id="adaption/darkpattern-court-test",
    )
    service = ExtractionService(Settings(gemini_api_key=None))
    service.gemini = GeminiExtractor(keyed, client=fake)
    client.app.state.settings = keyed
    client.app.state.extractor = service

    def _adaption_handler(request: httpx.Request) -> httpx.Response:
        payload = {
            "clause_id": 2,
            "category": "Basket Sneaking",
            "ccpa_citation": canonical_ccpa_citation(2),
            "dpdp_citation": None,
            "severity": 8,
            "confidence": 0.94,
            "plain_english_explanation": "Checkout pre-ticked a Rs 2 donation and added Rs 45 handling/platform fees at payment.",
            "hindi_consumer_summary": "चेकआउट के समय आपकी सहमति के बिना दान और छिपे शुल्क जोड़े गए।",
        }
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(payload)}}]})

    client.app.state.adaption_transport = httpx.MockTransport(_adaption_handler)


def _preset_uploads(preset_id: str) -> tuple[list[tuple[str, tuple[str, bytes, str]]], dict[str, dict]]:
    frames, screens = render_preset(PRESETS_BY_ID[preset_id])
    uploads = [("files", (f"shot-{f.index + 1}.png", f.png_bytes, "image/png")) for f in frames]
    truth = {f.sha256: _wire(s) for f, s in zip(frames, screens, strict=True)}
    return uploads, truth


# ----------------------------------------------------------------------------- fixtures


@pytest.fixture(scope="module")
def client() -> TestClient:
    with TestClient(app) as c:
        assert c.get("/api/v1/cases/presets").status_code == 200  # waits for seeding
        yield c


# ----------------------------------------------------------------------------- ops + presets


def test_health(client: TestClient) -> None:
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["storage_backend"] == "memory"
    assert body["presets_ready"] is True
    assert body["vlm_configured"] is False
    assert client.get("/health").headers["x-request-id"]
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/v1/health").status_code == 200


def test_request_id_is_propagated(client: TestClient) -> None:
    rid = "trace-0123456789"
    assert client.get("/health", headers={"X-Request-ID": rid}).headers["x-request-id"] == rid


def test_cors_allows_vercel_and_localhost(client: TestClient) -> None:
    for origin in ("https://darkpattern-court.vercel.app", "https://preview.consent-forensics.vercel.app", "http://localhost:3000"):
        r = client.options("/api/v1/cases/presets", headers={"Origin": origin, "Access-Control-Request-Method": "GET"})
        assert r.headers.get("access-control-allow-origin") == origin
        for analyze_path in ("/api/v1/audits/analyze", "/api/analyze"):
            preflight = client.options(
                analyze_path,
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type",
                },
            )
            assert preflight.status_code == 200
            assert preflight.headers.get("access-control-allow-origin") == origin
    r = client.options("/api/v1/cases/presets", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in r.headers


def test_presets_catalogue(client: TestClient) -> None:
    presets = {p["id"]: p for p in client.get("/api/v1/cases/presets").json()}
    assert list(presets) == ["qc-497", "fin-enach", "ott-roach"]
    assert presets["qc-497"]["detected_clauses"] == [2, 8]
    assert presets["fin-enach"]["detected_clauses"] == [4]
    assert presets["fin-enach"]["dpdp_sections"] == ["6(4)"]
    assert set(presets["ott-roach"]["headline_clauses"]) <= set(presets["ott-roach"]["detected_clauses"])
    for p in presets.values():
        assert 1.0 <= p["choice_asymmetry_index"] <= 10.0
        assert p["dossier_pdf_url"].endswith(f"/api/v1/audits/{p['id']}/dossier.pdf")


def test_quick_commerce_preset_metrics(client: TestClient) -> None:
    a = client.get("/api/v1/audits/qc-497").json()
    AuditResponseSchema.model_validate(a)
    assert (a["initial_price_inr"], a["final_price_inr"], a["price_drift_inr"]) == (450.0, 497.0, 47.0)
    assert a["click_depth_disparity"] == a["decline_clicks"] - a["accept_clicks"] == 1
    by_clause = {v["clause_id"]: v for v in a["violations"]}
    assert by_clause[2]["frame_index"] == 1 and by_clause[2]["bbox"] is not None
    assert by_clause[8]["frame_index"] == 2 and "₹45" in by_clause[8]["plain_english"]
    assert by_clause[8]["ccpa_citation"] == canonical_ccpa_citation(8)
    assert re.search(r"[ऀ-ॿ]", by_clause[2]["hindi_summary"])
    assert a["is_reference_case"] is True


def test_fintech_preset_forced_action_and_dpdp(client: TestClient) -> None:
    a = client.get("/api/v1/audits/fin-enach").json()
    assert a["price_drift_inr"] == 1499.0
    forced = [v for v in a["violations"] if v["clause_id"] == 4]
    assert len(forced) == 2
    dpdp = [v for v in forced if v["dpdp_citation"]]
    assert dpdp and dpdp[0]["dpdp_citation"] == DPDP_SECTION_6_4.official_citation
    assert "13 May 2027" in dpdp[0]["plain_english"]
    assert any(e["target_index"] == -1 and not e["is_accept_path"] and e["click_cost"] >= 4 for e in a["edges"])


def test_ott_preset_roach_motel(client: TestClient) -> None:
    a = client.get("/api/v1/audits/ott-roach").json()
    assert (a["accept_clicks"], a["decline_clicks"]) == (1, 6)
    assert {v["clause_id"] for v in a["violations"]} == {3, 5, 6}
    assert a["choice_asymmetry_index"] > 6.5
    trap = next(v for v in a["violations"] if v["clause_id"] == 5)
    assert trap["severity"] == "critical" and trap["dpdp_citation"]


def test_frame_integrity_and_caching(client: TestClient) -> None:
    a = client.get("/api/v1/audits/ott-roach").json()
    for screen, frame in zip(a["screens"], a["frames"], strict=True):
        raw = client.get(frame["image_url"].replace("http://testserver", ""))
        assert raw.headers["content-type"] == "image/png"
        assert hashlib.sha256(raw.content).hexdigest() == screen["sha256_hash"] == frame["sha256_hash"]
    first = client.get("/api/v1/audits/ott-roach/frames/0.png")
    assert client.get("/api/v1/audits/ott-roach/frames/0.png", headers={"If-None-Match": first.headers["etag"]}).status_code == 304
    annotated = client.get("/api/v1/audits/ott-roach/frames/3/annotated.png")
    assert annotated.status_code == 200 and annotated.content != client.get("/api/v1/audits/ott-roach/frames/3.png").content
    assert client.get("/api/v1/audits/ott-roach/frames/9.png").json()["error"]["code"] == "FRAME_NOT_FOUND"


def test_dossier_pdf(client: TestClient) -> None:
    r = client.get("/api/v1/audits/qc-497/dossier.pdf?download=true")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.content.startswith(b"%PDF-") and r.content.rstrip().endswith(b"%%EOF")
    assert r.headers["x-content-sha256"] == hashlib.sha256(r.content).hexdigest()
    assert "attachment" in r.headers["content-disposition"]
    assert len(re.findall(rb"/Type /Page\b", r.content)) >= 4


def test_errors_use_envelope(client: TestClient) -> None:
    missing = client.get("/api/v1/audits/does-not-exist")
    assert missing.status_code == 404
    body = missing.json()["error"]
    assert body["code"] == "AUDIT_NOT_FOUND" and body["request_id"]
    assert client.get("/api/v1/audits/BAD_ID!").json()["error"]["code"] == "VALIDATION_ERROR"


def test_analyze_without_vlm_is_503(client: TestClient) -> None:
    client.app.state.extractor = ExtractionService(Settings(gemini_api_key=None))
    client.app.state.settings = Settings(gemini_api_key=None)
    uploads, _ = _preset_uploads("qc-497")
    r = client.post("/api/v1/audits/analyze", files=uploads)
    assert r.status_code == 503 and r.json()["error"]["code"] == "EXTRACTION_UNAVAILABLE"


# ----------------------------------------------------------------------------- live analysis


def test_analyze_rejects_bad_signature(client: TestClient) -> None:
    _install_fake(client, FakeGenai({}))
    files = [("files", ("a.png", b"GIF89a....not a png", "image/png")), ("files", ("b.png", b"hello", "image/png"))]
    r = client.post("/api/v1/audits/analyze", files=files)
    assert r.status_code == 415 and r.json()["error"]["code"] == "UNSUPPORTED_MEDIA"


def test_analyze_requires_two_images(client: TestClient) -> None:
    uploads, truth = _preset_uploads("qc-497")
    _install_fake(client, FakeGenai(truth))
    r = client.post("/api/v1/audits/analyze", files=uploads[:1])
    assert r.status_code == 422 and r.json()["error"]["code"] == "TOO_FEW_FILES"


def test_analyze_rejects_identical_screenshots_with_400(client: TestClient) -> None:
    uploads, truth = _preset_uploads("qc-497")
    _install_fake(client, FakeGenai(truth))
    dup_a = uploads[0]
    dup_b = ("files", ("copy-01.png", dup_a[1][1], "image/png"))
    r = client.post("/api/v1/audits/analyze", files=[dup_a, dup_b])
    assert r.status_code == 400
    assert r.json()["detail"] == "Uploaded screenshots are identical. Please upload 2 to 6 different steps of a flow."
    assert r.json()["error"]["code"] == "IDENTICAL_SCREENSHOTS"


def test_analyze_falls_back_gracefully_when_adaption_returns_502(client: TestClient) -> None:
    uploads, truth = _preset_uploads("qc-497")
    _install_fake(client, FakeGenai(truth))
    client.app.state.adaption_transport = httpx.MockTransport(lambda req: httpx.Response(502, text="bad gateway"))
    r = client.post("/api/analyze", files=uploads, headers={"Origin": "https://consent-forensics.vercel.app"})
    assert r.status_code == 201
    body = r.json()
    assert body["engines"]["classifier"].endswith("(fallback)")
    assert len(body["violations"]) >= 1


def test_analyze_rejects_oversized_image(client: TestClient) -> None:
    uploads, truth = _preset_uploads("qc-497")
    _install_fake(client, FakeGenai(truth))
    big = b"\x89PNG\r\n\x1a\n" + b"\0" * (10 * 1024 * 1024 + 1)
    r = client.post("/api/v1/audits/analyze", files=[uploads[0], ("files", ("big.png", big, "image/png"))])
    assert r.status_code == 413 and r.json()["error"]["code"] == "FILE_TOO_LARGE"


def test_analyze_end_to_end_with_schema_repair(client: TestClient) -> None:
    uploads, truth = _preset_uploads("qc-497")
    fake = FakeGenai(truth, malformed_first=1)  # first VLM reply is malformed -> repair retry
    _install_fake(client, fake)
    r = client.post("/api/v1/audits/analyze", files=uploads, data={"session_title": "My grocery checkout"})
    assert r.status_code == 201, r.text
    a = r.json()
    assert fake.calls == len(uploads) + 1
    assert a["audit_id"].startswith("aud-") and a["session_title"] == "My grocery checkout"
    assert a["input_type"] == "images" and a["engines"]["extraction"].startswith("gemini:")
    assert a["price_drift_inr"] == 47.0
    assert {v["clause_id"] for v in a["violations"]} == {2, 8}
    for frame, (_, (_, data, _)) in zip(a["frames"], uploads, strict=True):
        assert frame["source_sha256"] == hashlib.sha256(data).hexdigest()
    again = client.get(f"/api/v1/audits/{a['audit_id']}").json()
    assert again == a
    pdf = client.get(f"/api/v1/audits/{a['audit_id']}/dossier.pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")


def test_analyze_extraction_failure_is_502_and_persists_nothing(client: TestClient) -> None:
    uploads, truth = _preset_uploads("fin-enach")
    fake = FakeGenai(truth, always_malformed=True)
    _install_fake(client, fake)
    store = client.app.state.store
    before = len(store._audits)  # noqa: SLF001 - test introspection of the memory store
    r = client.post("/api/v1/audits/analyze", files=uploads[:2])
    assert r.status_code == 502
    err = r.json()["error"]
    assert err["code"] == "EXTRACTION_FAILED" and "schema validation" in err["details"]["reason"]
    assert len(store._audits) == before  # noqa: SLF001
    assert fake.calls == 2 * 3  # 1 attempt + 2 repairs per frame


def test_gemini_extractor_repairs_then_validates() -> None:
    frames, screens = render_preset(PRESETS_BY_ID["ott-roach"])
    fake = FakeGenai({frames[3].sha256: _wire(screens[3])}, malformed_first=2)
    extractor = GeminiExtractor(Settings(gemini_api_key="k"), client=fake)
    screen = asyncio.run(extractor.extract(frames[3], 6))
    assert fake.calls == 3
    assert screen.sha256_hash == frames[3].sha256
    assert [e.label for e in screen.elements] == [e.label for e in screens[3].elements]
    fake2 = FakeGenai({}, always_malformed=True)
    with pytest.raises(ExtractionError):
        asyncio.run(GeminiExtractor(Settings(gemini_api_key="k"), client=fake2).extract(frames[3], 6))


# ----------------------------------------------------------------------------- benchmark


def test_adaption_benchmark(client: TestClient) -> None:
    from ai_pipeline import generate_dataset
    from ai_pipeline.adaption_client import AdaptionClient, ClientSettings, EndpointConfig

    data_dir = Path(__file__).resolve().parents[2] / "data"
    records = generate_dataset.load_jsonl(data_dir / generate_dataset.HELDOUT_FILE)
    gold = {r["flow_id"]: r["label"] for r in records}

    def oracle_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        flow_id = json.loads(body["messages"][-1]["content"])["flow_id"]
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": json.dumps(gold[flow_id], ensure_ascii=False)}}]},
        )

    def base_handler(request: httpx.Request) -> httpx.Response:
        payload = {
            "clause_id": 0,
            "category": "Compliant",
            "ccpa_citation": None,
            "dpdp_citation": None,
            "severity": 1,
            "confidence": 0.6,
            "plain_english_explanation": "No dark pattern detected in this checkout journey.",
            "hindi_consumer_summary": "इस प्रक्रिया में कोई डार्क पैटर्न नहीं मिला।",
        }
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)}}]})

    fast = ClientSettings(max_attempts=1)
    client.app.state.benchmark_clients = {
        "base": AdaptionClient(
            EndpointConfig(role="base", base_url="https://adaption.test/v1", api_key="k", model_id="base-test"),
            fast,
            transport=httpx.MockTransport(base_handler),
        ),
        "fine_tuned": AdaptionClient(
            EndpointConfig(role="fine_tuned", base_url="https://adaption.test/v1", api_key="k", model_id="ft-test"),
            fast,
            transport=httpx.MockTransport(oracle_handler),
        ),
    }
    try:
        first = client.get("/api/v1/metrics/adaption-benchmark?refresh=true").json()
        assert first["heldout"]["n"] == 11
        assert first["n_cases"] == 11
        assert first["systems"]["fine_tuned"]["metrics"]["category_accuracy"] == {"k": 11, "n": 11, "value": 1.0}
        assert len(first["systems"]["fine_tuned"]["confusion_matrix"]["matrix"]) == 9
        assert client.get("/api/v1/metrics/adaption-benchmark").json()["run_id"] == first["run_id"]
        assert client.get("/api/v1/metrics/adaption-benchmark?refresh=true").json()["run_id"] != first["run_id"]
    finally:
        for c in client.app.state.benchmark_clients.values():
            asyncio.run(c.aclose())
        client.app.state.benchmark_clients = None


# ----------------------------------------------------------------------------- units


def test_video_sampling_and_ssim_dedupe(tmp_path: Path) -> None:
    import cv2
    from PIL import Image

    frames, _ = render_preset(PRESETS_BY_ID["qc-497"])
    path = tmp_path / "rec.mp4"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 30, (540, 1140))
    for f in frames:
        base = cv2.cvtColor(np.asarray(Image.open(io.BytesIO(f.png_bytes)).resize((540, 1140))), cv2.COLOR_RGB2BGR)
        for k in range(60):
            img = base.copy()
            if (k // 15) % 2:
                cv2.rectangle(img, (20, 20), (24, 40), (0, 0, 0), -1)  # blinking caret: near-duplicate
            writer.write(img)
    writer.release()
    data = path.read_bytes()
    assert sniff_media(data[:32]) == "mp4"
    keyframes = _ingest_video("rec.mp4", data, Settings())
    assert len(keyframes) == 3
    assert all(re.fullmatch(r"[0-9a-f]{64}", k.sha256) for k in keyframes)
    assert {k.source_sha256 for k in keyframes} == {hashlib.sha256(data).hexdigest()}


def test_row_mapping_round_trip_and_digest(client: TestClient) -> None:
    stored = asyncio.run(client.app.state.store.get_audit("fin-enach"))
    rows = json.loads(json.dumps(audit_to_rows(stored)))
    rebuilt = rows_to_audit(*rows)
    assert rebuilt.response == stored.response
    assert canonical_audit_digest(rebuilt.response) == stored.audit_record_sha256


def test_cai_and_drift_are_deterministic() -> None:
    _, screens = render_preset(PRESETS_BY_ID["qc-497"])
    a = analyze_graph(screens, extraction_engine="test")
    b = analyze_graph(screens, extraction_engine="test")
    assert a.metrics.choice_asymmetry_index == b.metrics.choice_asymmetry_index
    assert 1.0 <= a.metrics.choice_asymmetry_index <= 10.0
    assert a.metrics.price_drift_inr == round(a.metrics.final_price_inr - a.metrics.initial_price_inr, 2)


def test_vlm_payload_coercion() -> None:
    messy = [{
        "screen_label": "Checkout",
        "elements": [
            {"type": "button", "text": "No thanks", "box_2d": ["100", 50, 140, "400"], "is_pre_ticked": "false"},
            {"element_type": "Primary Button", "label": "Pay ₹497", "bbox": {"x": 10, "y": 900, "width": 980, "height": 60}},
            {"element_type": "checkbox", "label": "Donate", "box_2d": [1, 2, 3]},
        ],
        "line_items": [{"label": "Handling fee", "amount_inr": "₹1,499.50", "is_hidden_or_added": "yes"},
                       {"label": "Delivery", "amount_inr": "FREE"}],
        "step_total_inr": "Rs. 497",
    }]
    out = coerce_vlm_payload(messy)
    assert [e["element_type"] for e in out["elements"]] == ["secondary_decline_control", "primary_accept_cta"]
    assert out["elements"][1]["box_2d"] == [900, 10, 960, 990]
    assert out["line_items"][0] == {"label": "Handling fee", "amount_inr": 1499.5, "is_hidden_or_added": True}
    assert out["line_items"][1]["amount_inr"] == 0.0 and out["step_total_inr"] == 497.0


def test_indian_number_format() -> None:
    assert format_inr(150000) == "1,50,000"
    assert format_inr(56999) == "56,999"
    assert format_inr(45.5) == "45.50"
    assert format_inr(2) == "2"


def test_hindi_markup_never_switches_font_inside_a_word() -> None:
    markup = hindi_markup("खंड 2 'बास्केट स्नीकिंग' (“Donate ₹2”) DPDP-धारा 6(4)")
    flat = markup.replace('<font name="CF-Sans">', "\x01").replace("</font>", "\x02")
    for token in flat.split():
        if "\x01" in token or "\x02" in token:
            assert not re.search(r"[\u0900-\u097F]", token), token


def test_list_audits_paginated_and_ordered(client: TestClient) -> None:
    r = client.get("/api/v1/audits?limit=2&offset=0")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] >= 3
    assert len(body["items"]) == 2
    assert body["items"][0]["created_at"] >= body["items"][1]["created_at"]


def test_sample_bundle_zip_renders_three_pngs(client: TestClient) -> None:
    import zipfile

    r = client.get("/api/v1/cases/sample-bundle.zip")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    assert r.headers["x-content-sha256"] == hashlib.sha256(r.content).hexdigest()
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        names = zf.namelist()
        pngs = [n for n in names if n.endswith(".png")]
        assert len(pngs) == 3
        for name in pngs:
            assert zf.read(name).startswith(b"\x89PNG\r\n\x1a\n")


def test_analyze_rate_limiter_enforces_429(client: TestClient) -> None:
    from app.main import _AnalyzeRateLimiter

    orig_limiter = client.app.state.analyze_limiter
    client.app.state.analyze_limiter = _AnalyzeRateLimiter(1)
    try:
        client.app.state.extractor = ExtractionService(Settings(gemini_api_key=None))
        uploads, _ = _preset_uploads("qc-497")
        first = client.post("/api/v1/audits/analyze", files=uploads)
        assert first.status_code == 503  # passed limiter, stopped at VLM check
        second = client.post("/api/v1/audits/analyze", files=uploads)
        assert second.status_code == 429
        assert second.json()["error"]["code"] == "RATE_LIMITED"
        assert int(second.headers["retry-after"]) >= 1
    finally:
        client.app.state.analyze_limiter = orig_limiter


def test_supabase_storage_forces_http1_limits_concurrency_and_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import threading
    import time
    import httpx
    from app.storage import StorageError, SupabaseEvidenceStore

    settings = Settings(
        supabase_url="https://example.supabase.co",
        supabase_secret_key="sb_secret_test",
        supabase_timeout_seconds=15,
    )
    store = SupabaseEvidenceStore(settings)
    try:
        assert store._http_client._transport._pool._http2 is False
        assert store._upload_backoffs == (0.3, 0.8, 1.5)

        sleep_calls: list[float] = []
        orig_sleep = asyncio.sleep

        async def fast_sleep(delay: float) -> None:
            sleep_calls.append(delay)
            await orig_sleep(0)

        monkeypatch.setattr(asyncio, "sleep", fast_sleep)

        attempts_by_path: dict[str, int] = {}
        active_uploads = 0
        max_concurrent = 0
        lock = threading.Lock()

        class FakeBucket:
            def upload(self, path: str, data: bytes, options: dict[str, str]) -> None:
                nonlocal active_uploads, max_concurrent
                with lock:
                    active_uploads += 1
                    max_concurrent = max(max_concurrent, active_uploads)
                    attempt = attempts_by_path.get(path, 0) + 1
                    attempts_by_path[path] = attempt
                try:
                    time.sleep(0.01)
                    if path == "retry.png" and attempt <= 3:
                        if attempt == 1:
                            raise httpx.RemoteProtocolError("Server disconnected")
                        if attempt == 2:
                            raise httpx.ConnectError("connection reset")
                        raise httpx.ReadTimeout("timed out")
                    if path == "perm-fail.png":
                        raise httpx.RemoteProtocolError("Server disconnected")
                finally:
                    with lock:
                        active_uploads -= 1

        monkeypatch.setattr(store, "_bucket", lambda: FakeBucket())

        async def run_concurrent() -> None:
            await asyncio.gather(
                store.put_object("a.png", b"1", "image/png"),
                store.put_object("b.png", b"2", "image/png"),
                store.put_object("c.png", b"3", "image/png"),
                store.put_object("retry.png", b"4", "image/png"),
            )

        asyncio.run(run_concurrent())
        assert max_concurrent <= 2
        assert attempts_by_path["retry.png"] == 4
        assert sleep_calls == [0.3, 0.8, 1.5]

        sleep_calls.clear()
        with pytest.raises(StorageError, match="Server disconnected"):
            asyncio.run(store.put_object("perm-fail.png", b"5", "image/png"))
        assert attempts_by_path["perm-fail.png"] == 4
        assert sleep_calls == [0.3, 0.8, 1.5]
    finally:
        store.close()

