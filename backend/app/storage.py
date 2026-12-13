"""Evidence persistence: Supabase (PostgreSQL + Storage) with an in-memory fallback.

Both backends share one relational row mapping (``audit_to_rows`` /
``rows_to_audit``) so the in-memory store exercises exactly the shape that is
written to PostgreSQL.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx

from .config import Settings
from .schemas import (
    AuditResponseSchema,
    BenchmarkResponse,
    BoundingBox,
    CAIBreakdown,
    EngineInfo,
    FrameAsset,
    PriceLineItem,
    ScreenExtractionSchema,
    TransitionEdge,
    UIElementNode,
    ViolationFinding,
)

log = logging.getLogger("consent_forensics.storage")

_UPLOAD_MAX_CONCURRENCY = 2
_UPLOAD_RETRY_BACKOFFS: tuple[float, ...] = (0.3, 0.8, 1.5)
_RETRYABLE_UPLOAD_ERRORS = (httpx.RemoteProtocolError, httpx.ConnectError, httpx.ReadTimeout)


def _is_retryable_upload_error(exc: BaseException) -> bool:
    return isinstance(exc, _RETRYABLE_UPLOAD_ERRORS) or isinstance(
        getattr(exc, "__cause__", None), _RETRYABLE_UPLOAD_ERRORS
    )


class StorageError(RuntimeError):
    """Raised when the evidence store cannot complete an operation."""


# ----------------------------------------------------------------------------- paths


def frame_object_path(audit_id: str, screen_index: int, sha256: str) -> str:
    return f"audits/{audit_id}/frames/{screen_index:02d}-{sha256[:16]}.png"


def annotated_object_path(audit_id: str, screen_index: int) -> str:
    return f"audits/{audit_id}/annotated/{screen_index:02d}.png"


def dossier_object_path(audit_id: str) -> str:
    return f"audits/{audit_id}/dossier.pdf"


def api_frame_url(audit_id: str, screen_index: int, annotated: bool = False) -> str:
    suffix = f"{screen_index}/annotated.png" if annotated else f"{screen_index}.png"
    return f"/api/v1/audits/{audit_id}/frames/{suffix}"


def api_dossier_url(audit_id: str) -> str:
    return f"/api/v1/audits/{audit_id}/dossier.pdf"


# ----------------------------------------------------------------------------- record


@dataclass(slots=True)
class StoredAudit:
    """An audit plus where its evidence objects live. URLs inside ``response`` are API-relative."""

    response: AuditResponseSchema
    frame_paths: dict[int, str]
    annotated_paths: dict[int, str]
    dossier_path: str | None
    dossier_sha256: str | None
    preset_version: str | None = None
    audit_record_sha256: str = field(default="")

    def __post_init__(self) -> None:
        if not self.audit_record_sha256:
            self.audit_record_sha256 = canonical_audit_digest(self.response)


def canonical_audit_digest(response: AuditResponseSchema) -> str:
    """SHA-256 over the canonical JSON of the evidential content (URLs excluded)."""
    payload = response.model_dump(
        mode="json",
        exclude={
            "dossier_pdf_url": True,
            "audit_record_sha256": True,
            "frames": {"__all__": {"image_url", "annotated_image_url"}},
        },
    )
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def audit_to_rows(stored: StoredAudit) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    r = stored.response
    audit_row = {
        "id": r.audit_id,
        "session_title": r.session_title,
        "input_type": r.input_type,
        "is_reference_case": r.is_reference_case,
        "preset_version": stored.preset_version,
        "choice_asymmetry_index": r.choice_asymmetry_index,
        "accept_clicks": r.accept_clicks,
        "decline_clicks": r.decline_clicks,
        "initial_price_inr": r.initial_price_inr,
        "final_price_inr": r.final_price_inr,
        "price_drift_inr": r.price_drift_inr,
        "cai_breakdown": r.cai_breakdown.model_dump(mode="json"),
        "edges": [e.model_dump(mode="json") for e in r.edges],
        "consumer_summary_en": r.consumer_summary_en,
        "consumer_summary_hi": r.consumer_summary_hi,
        "engines": r.engines.model_dump(mode="json"),
        "dossier_storage_path": stored.dossier_path,
        "dossier_sha256": stored.dossier_sha256,
        "audit_record_sha256": stored.audit_record_sha256,
        "created_at": r.created_at.astimezone(UTC).isoformat(),
    }
    frames_by_index = {f.screen_index: f for f in r.frames}
    frame_rows = []
    for screen in r.screens:
        asset = frames_by_index[screen.screen_index]
        frame_rows.append(
            {
                "audit_id": r.audit_id,
                "screen_index": screen.screen_index,
                "screen_label": screen.screen_label,
                "filename": asset.filename,
                "source_sha256": asset.source_sha256,
                "sha256_hash": screen.sha256_hash,
                "width_px": screen.width_px,
                "height_px": screen.height_px,
                "storage_path": stored.frame_paths[screen.screen_index],
                "annotated_storage_path": stored.annotated_paths[screen.screen_index],
                "elements": [e.model_dump(mode="json") for e in screen.elements],
                "line_items": [li.model_dump(mode="json") for li in screen.line_items],
                "step_total_inr": screen.step_total_inr,
            }
        )
    violation_rows = [
        {
            "audit_id": r.audit_id,
            "ordinal": i + 1,
            "clause_id": v.clause_id,
            "category": v.category,
            "ccpa_citation": v.ccpa_citation,
            "dpdp_citation": v.dpdp_citation,
            "severity": v.severity,
            "confidence": round(v.confidence, 3),
            "frame_index": v.frame_index,
            "plain_english": v.plain_english,
            "hindi_summary": v.hindi_summary,
            "bbox": v.bbox.model_dump(mode="json") if v.bbox else None,
        }
        for i, v in enumerate(r.violations)
    ]
    return audit_row, frame_rows, violation_rows


def _num(value: Any) -> float | None:
    return None if value is None else float(value)


def rows_to_audit(
    audit_row: dict[str, Any], frame_rows: list[dict[str, Any]], violation_rows: list[dict[str, Any]]
) -> StoredAudit:
    audit_id = audit_row["id"]
    frame_rows = sorted(frame_rows, key=lambda row: int(row["screen_index"]))
    violation_rows = sorted(violation_rows, key=lambda row: int(row["ordinal"]))
    screens = [
        ScreenExtractionSchema(
            screen_index=int(row["screen_index"]),
            screen_label=row["screen_label"],
            sha256_hash=str(row["sha256_hash"]).strip(),
            width_px=int(row["width_px"]),
            height_px=int(row["height_px"]),
            elements=[UIElementNode.model_validate(e) for e in row.get("elements") or []],
            line_items=[PriceLineItem.model_validate(li) for li in row.get("line_items") or []],
            step_total_inr=_num(row.get("step_total_inr")),
        )
        for row in frame_rows
    ]
    frames = [
        FrameAsset(
            screen_index=int(row["screen_index"]),
            filename=row["filename"],
            source_sha256=str(row["source_sha256"]).strip(),
            sha256_hash=str(row["sha256_hash"]).strip(),
            width_px=int(row["width_px"]),
            height_px=int(row["height_px"]),
            image_url=api_frame_url(audit_id, int(row["screen_index"])),
            annotated_image_url=api_frame_url(audit_id, int(row["screen_index"]), annotated=True),
        )
        for row in frame_rows
    ]
    violations = [
        ViolationFinding(
            clause_id=int(row["clause_id"]),
            category=row["category"],
            ccpa_citation=row["ccpa_citation"],
            dpdp_citation=row.get("dpdp_citation"),
            severity=row["severity"],
            confidence=float(row["confidence"]),
            frame_index=int(row["frame_index"]),
            plain_english=row["plain_english"],
            hindi_summary=row["hindi_summary"],
            bbox=BoundingBox.model_validate(row["bbox"]) if row.get("bbox") else None,
        )
        for row in violation_rows
    ]
    accept = int(audit_row["accept_clicks"])
    decline = int(audit_row["decline_clicks"])
    created_at = audit_row["created_at"]
    if isinstance(created_at, str):
        created_at = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    response = AuditResponseSchema(
        audit_id=audit_id,
        session_title=audit_row["session_title"],
        input_type=audit_row["input_type"],
        created_at=created_at,
        choice_asymmetry_index=float(audit_row["choice_asymmetry_index"]),
        accept_clicks=accept,
        decline_clicks=decline,
        initial_price_inr=_num(audit_row.get("initial_price_inr")),
        final_price_inr=_num(audit_row.get("final_price_inr")),
        price_drift_inr=float(audit_row.get("price_drift_inr") or 0.0),
        screens=screens,
        edges=[TransitionEdge.model_validate(e) for e in audit_row.get("edges") or []],
        violations=violations,
        dossier_pdf_url=api_dossier_url(audit_id),
        click_depth_disparity=decline - accept,
        cai_breakdown=CAIBreakdown.model_validate(audit_row["cai_breakdown"]),
        frames=frames,
        consumer_summary_en=audit_row["consumer_summary_en"],
        consumer_summary_hi=audit_row["consumer_summary_hi"],
        engines=EngineInfo.model_validate(audit_row["engines"]),
        is_reference_case=bool(audit_row.get("is_reference_case")),
        audit_record_sha256=audit_row.get("audit_record_sha256") or "",
    )
    return StoredAudit(
        response=response,
        frame_paths={int(r["screen_index"]): r["storage_path"] for r in frame_rows},
        annotated_paths={int(r["screen_index"]): r["annotated_storage_path"] for r in frame_rows},
        dossier_path=audit_row.get("dossier_storage_path"),
        dossier_sha256=audit_row.get("dossier_sha256"),
        preset_version=audit_row.get("preset_version"),
        audit_record_sha256=audit_row.get("audit_record_sha256") or "",
    )


# ----------------------------------------------------------------------------- protocol


class EvidenceStore(Protocol):
    backend_name: str

    async def put_object(self, path: str, data: bytes, content_type: str) -> None: ...
    async def get_object(self, path: str) -> bytes | None: ...
    async def save_audit(self, stored: StoredAudit) -> None: ...
    async def get_audit(self, audit_id: str) -> StoredAudit | None: ...
    async def list_audits(
        self, *, limit: int = 20, offset: int = 0, include_presets: bool = True
    ) -> tuple[list[dict[str, Any]], int]: ...
    async def get_preset_version(self, audit_id: str) -> str | None: ...
    async def list_reference_audits(self) -> list[StoredAudit]: ...
    async def save_benchmark(self, run: BenchmarkResponse) -> None: ...
    async def latest_benchmark(self) -> BenchmarkResponse | None: ...
    async def ping(self) -> bool: ...


# ----------------------------------------------------------------------------- in-memory


class InMemoryEvidenceStore:
    """Process-local store used when Supabase is not configured (dev, tests, demos)."""

    backend_name = "memory"

    def __init__(self) -> None:
        self._objects: dict[str, tuple[bytes, str]] = {}
        self._audits: dict[str, tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]] = {}
        self._benchmarks: list[dict[str, Any]] = []
        self._lock = asyncio.Lock()

    async def put_object(self, path: str, data: bytes, content_type: str) -> None:
        async with self._lock:
            self._objects[path] = (bytes(data), content_type)

    async def get_object(self, path: str) -> bytes | None:
        item = self._objects.get(path)
        return item[0] if item else None

    async def save_audit(self, stored: StoredAudit) -> None:
        audit_row, frame_rows, violation_rows = audit_to_rows(stored)
        # Round-trip through JSON to mirror what PostgreSQL would hand back.
        snapshot = json.loads(json.dumps([audit_row, frame_rows, violation_rows]))
        async with self._lock:
            self._audits[stored.response.audit_id] = (snapshot[0], snapshot[1], snapshot[2])

    async def get_audit(self, audit_id: str) -> StoredAudit | None:
        rows = self._audits.get(audit_id)
        return rows_to_audit(*rows) if rows else None

    async def list_audits(
        self, *, limit: int = 20, offset: int = 0, include_presets: bool = True
    ) -> tuple[list[dict[str, Any]], int]:
        records = []
        for audit_row, frame_rows, violation_rows in self._audits.values():
            if not include_presets and audit_row.get("is_reference_case"):
                continue
            records.append(
                {
                    **audit_row,
                    "audit_frames": [{"screen_index": f["screen_index"]} for f in frame_rows],
                    "detected_violations": [{"clause_id": v["clause_id"]} for v in violation_rows],
                }
            )
        records.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        total = len(records)
        return records[offset : offset + limit], total

    async def get_preset_version(self, audit_id: str) -> str | None:
        rows = self._audits.get(audit_id)
        return rows[0].get("preset_version") if rows else None

    async def list_reference_audits(self) -> list[StoredAudit]:
        return [rows_to_audit(*rows) for rows in self._audits.values() if rows[0].get("is_reference_case")]

    async def save_benchmark(self, run: BenchmarkResponse) -> None:
        async with self._lock:
            self._benchmarks.append(run.model_dump(mode="json"))

    async def latest_benchmark(self) -> BenchmarkResponse | None:
        return BenchmarkResponse.model_validate(self._benchmarks[-1]) if self._benchmarks else None

    async def ping(self) -> bool:
        return True


# ----------------------------------------------------------------------------- supabase


class SupabaseEvidenceStore:
    """supabase-py backed store. The sync client is driven from worker threads."""

    backend_name = "supabase"

    def __init__(self, settings: Settings) -> None:
        from supabase import create_client
        from supabase.lib.client_options import SyncClientOptions

        supabase_key = settings.resolved_supabase_key
        assert settings.supabase_url and supabase_key
        self._bucket_name = settings.supabase_bucket
        self._http_client = httpx.Client(
            http2=False,
            timeout=settings.supabase_timeout_seconds,
            follow_redirects=True,
        )
        self._upload_semaphore = asyncio.Semaphore(_UPLOAD_MAX_CONCURRENCY)
        self._upload_semaphore_loop: asyncio.AbstractEventLoop | None = None
        self._upload_backoffs: tuple[float, ...] = _UPLOAD_RETRY_BACKOFFS
        self._client = create_client(
            settings.supabase_url.strip().rstrip("/"),
            supabase_key,
            options=SyncClientOptions(
                httpx_client=self._http_client,
                postgrest_client_timeout=settings.supabase_timeout_seconds,
                storage_client_timeout=settings.supabase_timeout_seconds,
                auto_refresh_token=False,
                persist_session=False,
            ),
        )
        self._ping_cache: tuple[float, bool] = (0.0, False)

    def close(self) -> None:
        self._http_client.close()

    async def _run(self, op: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
        started = time.perf_counter()
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        except Exception as exc:  # supabase-py raises a variety of transport/API errors
            log.error("supabase.%s_failed", op, extra={"error": repr(exc)[:500]})
            raise StorageError(f"Supabase {op} failed: {exc}") from exc
        finally:
            log.debug("supabase.%s", op, extra={"duration_ms": round((time.perf_counter() - started) * 1000, 1)})

    def _bucket(self) -> Any:
        return self._client.storage.from_(self._bucket_name)

    def _get_upload_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._upload_semaphore_loop is None:
            self._upload_semaphore_loop = loop
        elif self._upload_semaphore_loop is not loop:
            self._upload_semaphore = asyncio.Semaphore(_UPLOAD_MAX_CONCURRENCY)
            self._upload_semaphore_loop = loop
        return self._upload_semaphore

    async def put_object(self, path: str, data: bytes, content_type: str) -> None:
        options = {"content-type": content_type, "cache-control": "31536000", "upsert": "true"}
        async with self._get_upload_semaphore():
            total_attempts = len(self._upload_backoffs) + 1
            for attempt in range(total_attempts):
                started = time.perf_counter()
                try:
                    await asyncio.to_thread(self._bucket().upload, path, data, options)
                    log.debug(
                        "supabase.storage_upload",
                        extra={
                            "path": path,
                            "attempt": attempt + 1,
                            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                        },
                    )
                    return
                except Exception as exc:
                    if _is_retryable_upload_error(exc) and attempt < len(self._upload_backoffs):
                        delay = self._upload_backoffs[attempt]
                        log.warning(
                            "supabase.storage_upload_retry",
                            extra={
                                "path": path,
                                "attempt": attempt + 1,
                                "delay_s": delay,
                                "error": repr(exc)[:300],
                            },
                        )
                        await asyncio.sleep(delay)
                        continue
                    log.error(
                        "supabase.storage_upload_failed",
                        extra={"path": path, "attempts": attempt + 1, "error": repr(exc)[:500]},
                    )
                    raise StorageError(f"Supabase storage_upload failed: {exc}") from exc

    async def get_object(self, path: str) -> bytes | None:
        def _download() -> bytes | None:
            from storage3.exceptions import StorageApiError

            try:
                return self._bucket().download(path)
            except StorageApiError as exc:
                if str(getattr(exc, "status", "")) in {"400", "404"} or "not found" in str(exc).lower():
                    return None
                raise

        return await self._run("storage_download", _download)

    async def save_audit(self, stored: StoredAudit) -> None:
        audit_row, frame_rows, violation_rows = audit_to_rows(stored)
        params = {"p_audit": audit_row, "p_frames": frame_rows, "p_violations": violation_rows}
        await self._run("persist_audit", lambda: self._client.rpc("persist_audit", params).execute())

    def _select_audit(self) -> Any:
        return self._client.table("audits").select("*, audit_frames(*), detected_violations(*)")

    @staticmethod
    def _from_embedded(row: dict[str, Any]) -> StoredAudit:
        frames = row.pop("audit_frames", None) or []
        violations = row.pop("detected_violations", None) or []
        return rows_to_audit(row, frames, violations)

    async def get_audit(self, audit_id: str) -> StoredAudit | None:
        res = await self._run("get_audit", lambda: self._select_audit().eq("id", audit_id).limit(1).execute())
        return self._from_embedded(res.data[0]) if res.data else None

    async def list_audits(
        self, *, limit: int = 20, offset: int = 0, include_presets: bool = True
    ) -> tuple[list[dict[str, Any]], int]:
        def _query() -> Any:
            q = self._client.table("audits").select(
                "id, session_title, input_type, is_reference_case, choice_asymmetry_index, "
                "accept_clicks, decline_clicks, price_drift_inr, initial_price_inr, final_price_inr, "
                "created_at, audit_frames(screen_index), detected_violations(clause_id)",
                count="exact",
            )
            if not include_presets:
                q = q.eq("is_reference_case", False)
            return q.order("created_at", desc=True).range(offset, offset + limit - 1).execute()

        res = await self._run("list_audits", _query)
        rows = [dict(r) for r in (res.data or [])]
        total = int(res.count) if res.count is not None else len(rows)
        return rows, total

    async def get_preset_version(self, audit_id: str) -> str | None:
        res = await self._run(
            "get_preset_version",
            lambda: self._client.table("audits").select("preset_version").eq("id", audit_id).limit(1).execute(),
        )
        return res.data[0].get("preset_version") if res.data else None

    async def list_reference_audits(self) -> list[StoredAudit]:
        res = await self._run(
            "list_reference_audits",
            lambda: self._select_audit().eq("is_reference_case", True).order("id").execute(),
        )
        return [self._from_embedded(row) for row in res.data or []]

    async def save_benchmark(self, run: BenchmarkResponse) -> None:
        full_dump = run.model_dump(mode="json")
        row = {
            "id": run.run_id,
            "created_at": full_dump["created_at"],
            "engine": run.engine,
            "model": run.model,
            "n_cases": run.n_cases,
            "precision": run.precision,
            "recall": run.recall,
            "f1": run.f1,
            "mean_latency_ms": run.mean_latency_ms,
            "p95_latency_ms": run.p95_latency_ms,
            "per_clause": run.per_clause,
            "cases": run.cases,
            "notes": "\n".join(run.notes),
            "report": full_dump,
        }
        await self._run("save_benchmark", lambda: self._client.table("benchmark_runs").insert(row).execute())

    async def latest_benchmark(self) -> BenchmarkResponse | None:
        res = await self._run(
            "latest_benchmark",
            lambda: self._client.table("benchmark_runs").select("*").order("created_at", desc=True).limit(1).execute(),
        )
        if not res.data:
            return None
        row = dict(res.data[0])
        if isinstance(row.get("report"), dict):
            return BenchmarkResponse.model_validate(row["report"])
        return None

    async def ping(self) -> bool:
        checked_at, ok = self._ping_cache
        if time.monotonic() - checked_at < 30:
            return ok
        try:
            await self._run("ping", lambda: self._client.table("audits").select("id").limit(1).execute())
            ok = True
        except StorageError:
            ok = False
        self._ping_cache = (time.monotonic(), ok)
        return ok


def build_store(settings: Settings) -> EvidenceStore:
    if settings.supabase_enabled:
        log.info("storage.backend_selected", extra={"backend": "supabase", "bucket": settings.supabase_bucket})
        return SupabaseEvidenceStore(settings)
    log.warning("storage.backend_selected", extra={"backend": "memory", "reason": "SUPABASE_URL not configured"})
    return InMemoryEvidenceStore()
