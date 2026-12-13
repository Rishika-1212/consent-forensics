"""Consent-Forensics (DarkPattern-Court) API.

Endpoints
  GET  /health  (alias: /api/v1/health)
  GET  /api/v1/cases/presets
  POST /api/v1/audits/analyze
  GET  /api/v1/audits/{audit_id}
  GET  /api/v1/audits/{audit_id}/dossier.pdf
  GET  /api/v1/audits/{audit_id}/frames/{screen_index}.png            (normalized evidence frame)
  GET  /api/v1/audits/{audit_id}/frames/{screen_index}/annotated.png  (red evidence overlays)
  GET  /api/v1/metrics/adaption-benchmark
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import re
import sys
import time
import uuid
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path as FsPath
from typing import Annotated, Any

from fastapi import FastAPI, File, Form, Path, Query, Request, UploadFile, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from ai_pipeline import adaption_client, evaluate_benchmark, generate_dataset
from ai_pipeline.adaption_client import (
    AdaptionClient,
    AdaptionConfigError,
    AdaptionError,
    ClientSettings,
    EndpointConfig,
)

from . import __version__
from .config import Settings, get_settings
from .pipeline import finalize_audit, regenerate_dossier
from .presets_seeder import PRESETS, PRESETS_BY_ID, render_sample_bundle_zip, seed_presets
from .schemas import (
    AuditListResponse,
    AuditResponseSchema,
    AuditSummary,
    BenchmarkResponse,
    ErrorResponse,
    HealthResponse,
    PresetSummary,
)
from .storage import EvidenceStore, StorageError, StoredAudit, build_store
from .vision_ingestion import (
    ExtractionError,
    ExtractionService,
    ExtractionUnavailableError,
    IngestionError,
    ingest_uploads,
)

AUDIT_ID_PATTERN = r"^[a-z0-9][a-z0-9-]{2,63}$"
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,128}$")
request_id_ctx: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
log = logging.getLogger("consent_forensics.api")


# ----------------------------------------------------------------------------- logging


class JsonFormatter(logging.Formatter):
    _reserved = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime", "taskName"}

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        rid = request_id_ctx.get()
        if rid:
            payload["request_id"] = rid
        for key, value in record.__dict__.items():
            if key not in self._reserved and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers[:] = []
        logging.getLogger(name).propagate = True
    logging.getLogger("uvicorn.access").disabled = True
    for noisy in ("httpx", "httpx2", "httpcore", "hpack", "PIL", "google_genai", "fontTools"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ----------------------------------------------------------------------------- errors


class AppError(Exception):
    def __init__(self, status_code: int, code: str, message: str, details: Any = None, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status_code, self.code, self.message, self.details, self.headers = status_code, code, message, details, headers


def error_response(status_code: int, code: str, message: str, details: Any = None, headers: dict[str, str] | None = None) -> JSONResponse:
    rid = request_id_ctx.get()
    body = {
        "detail": message,
        "error": {"code": code, "message": message, "request_id": rid, "details": jsonable_encoder(details)},
    }
    merged = {"X-Request-ID": rid} if rid else {}
    merged.update(headers or {})
    return JSONResponse(status_code=status_code, content=body, headers=merged)


ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (400, 413, 415, 422, 429, 500, 502, 503)
}


class _AnalyzeRateLimiter:
    """Sliding-window per-IP rate limiter for POST /api/v1/audits/analyze."""

    def __init__(self, max_per_minute: int) -> None:
        self.max_per_minute = max(1, max_per_minute)
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    async def check(self, key: str) -> int | None:
        now = time.monotonic()
        cutoff = now - 60.0
        async with self._lock:
            q = self._hits[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.max_per_minute:
                retry_after = max(1, int(60.0 - (now - q[0])) + 1)
                return retry_after
            q.append(now)
            return None


# ----------------------------------------------------------------------------- lifespan


async def _seed_reference_cases(app: FastAPI) -> None:
    store: EvidenceStore = app.state.store
    started = time.perf_counter()
    try:
        seeded = await seed_presets(store)
        app.state.presets_error = None
        log.info("presets.ready", extra={"seeded": seeded, "duration_ms": round((time.perf_counter() - started) * 1000)})
    except Exception as exc:  # keep serving; presets endpoint reports the failure
        app.state.presets_error = f"{type(exc).__name__}: {exc}"
        log.exception("presets.seed_failed")
    finally:
        app.state.presets_ready.set()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    app.state.settings = settings
    app.state.store = build_store(settings)
    app.state.extractor = ExtractionService(settings)
    app.state.adaption_transport = None
    app.state.benchmark_clients = None
    app.state.analysis_slots = asyncio.Semaphore(max(1, settings.max_concurrent_analyses))
    app.state.analyze_limiter = _AnalyzeRateLimiter(settings.analyze_rate_limit_per_minute)
    app.state.presets_ready = asyncio.Event()
    app.state.presets_error = None

    for warning in settings.startup_warnings():
        log.warning("config.warning", extra={"detail": warning})

    log.info(
        "app.startup",
        extra={
            "version": __version__,
            "env": settings.app_env,
            "storage": app.state.store.backend_name,
            "extraction": app.state.extractor.primary_engine,
            "adaption_model": settings.adaption_model_id or None,
        },
    )
    seeder: asyncio.Task[None] | None = None
    if settings.seed_presets_on_startup:
        seeder = asyncio.create_task(_seed_reference_cases(app))
    else:
        app.state.presets_ready.set()
    try:
        yield
    finally:
        if seeder and not seeder.done():
            seeder.cancel()
        log.info("app.shutdown")


# ----------------------------------------------------------------------------- app


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Consent-Forensics (DarkPattern-Court) API",
        version=__version__,
        description="Forensic detection of CCPA-specified dark patterns with NCH/CCPA evidentiary dossiers.",
        lifespan=lifespan,
    )
    app.add_middleware(GZipMiddleware, minimum_size=2048, compresslevel=5)
    cors_regex = settings.cors_allow_origin_regex or r"https://([a-z0-9-]+\.)*vercel\.app"
    if "localhost" not in cors_regex:
        cors_regex = rf"(?:{cors_regex})|http://(?:localhost|127\.0\.0\.1)(?::\d+)?"
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allow_origins,
        allow_origin_regex=cors_regex,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "Content-Disposition", "X-Content-SHA256", "ETag"],
        max_age=600,
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if _REQUEST_ID_RE.match(incoming) else uuid.uuid4().hex
        token = request_id_ctx.set(rid)
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = rid
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            return response
        finally:
            log.info(
                "request.completed",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status": status_code,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    "client": request.client.host if request.client else None,
                },
            )
            request_id_ctx.reset(token)

    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return error_response(exc.status_code, exc.code, exc.message, exc.details, exc.headers)

    @app.exception_handler(IngestionError)
    async def _ingestion_error(_: Request, exc: IngestionError) -> JSONResponse:
        log.info("ingest.rejected", extra={"code": exc.code, "reason": exc.message})
        return error_response(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(ExtractionError)
    async def _extraction_error(_: Request, exc: ExtractionError) -> JSONResponse:
        log.error("vlm.extraction_failed", extra={"screen": exc.screen_index, "reason": exc.reason})
        code = status.HTTP_503_SERVICE_UNAVAILABLE if exc.transient else status.HTTP_502_BAD_GATEWAY
        return error_response(
            code,
            "EXTRACTION_FAILED",
            "The vision model could not produce a valid extraction for one of the screens. No audit was created.",
            {"screen_index": exc.screen_index, "reason": exc.reason},
            {"Retry-After": "30"} if exc.transient else None,
        )

    @app.exception_handler(ExtractionUnavailableError)
    async def _extraction_unavailable(_: Request, exc: ExtractionUnavailableError) -> JSONResponse:
        return error_response(503, "EXTRACTION_UNAVAILABLE", str(exc))

    @app.exception_handler(AdaptionError)
    async def _adaption_error(_: Request, exc: AdaptionError) -> JSONResponse:
        log.error("adaption.inference_failed", extra={"error": str(exc)})
        code = 503 if isinstance(exc, AdaptionConfigError) else 502
        return error_response(code, "CLASSIFICATION_FAILED", f"Statutory classifier failed: {exc}")

    @app.exception_handler(StorageError)
    async def _storage_error(_: Request, exc: StorageError) -> JSONResponse:
        return error_response(503, "STORAGE_UNAVAILABLE", "The evidence store is temporarily unavailable.", str(exc)[:300], {"Retry-After": "15"})

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(422, "VALIDATION_ERROR", "The request is invalid.", exc.errors())

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return error_response(exc.status_code, f"HTTP_{exc.status_code}", str(exc.detail))

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.exception("request.unhandled_error")
        return error_response(500, "INTERNAL_ERROR", "An unexpected error occurred.")

    _register_routes(app)
    return app


# ----------------------------------------------------------------------------- helpers


def _base_url(request: Request) -> str:
    settings: Settings = request.app.state.settings
    return settings.public_base_url or str(request.base_url).rstrip("/")


def _absolute(response: AuditResponseSchema, base: str) -> AuditResponseSchema:
    return response.model_copy(
        update={
            "dossier_pdf_url": base + response.dossier_pdf_url,
            "frames": [
                f.model_copy(update={"image_url": base + f.image_url, "annotated_image_url": base + f.annotated_image_url})
                for f in response.frames
            ],
        }
    )


async def _load(request: Request, audit_id: str) -> StoredAudit:
    stored = await request.app.state.store.get_audit(audit_id)
    if stored is None:
        raise AppError(404, "AUDIT_NOT_FOUND", f"No audit with id '{audit_id}'.")
    return stored


async def _await_presets(request: Request, timeout: float = 90.0) -> None:
    try:
        await asyncio.wait_for(request.app.state.presets_ready.wait(), timeout=timeout)
    except TimeoutError as exc:
        raise AppError(503, "PRESETS_WARMING_UP", "Reference cases are still being prepared.", headers={"Retry-After": "10"}) from exc
    if request.app.state.presets_error:
        raise AppError(503, "PRESETS_UNAVAILABLE", "Reference cases could not be prepared.", request.app.state.presets_error)


def _binary(request: Request, data: bytes, media_type: str, *, etag: str, cache: str, headers: dict[str, str] | None = None) -> Response:
    tag = f'"{etag}"'
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers={"ETag": tag, "Cache-Control": cache})
    return Response(content=data, media_type=media_type, headers={"ETag": tag, "Cache-Control": cache, **(headers or {})})


def _data_dir(settings: Settings) -> FsPath:
    if settings.heldout_data_dir:
        return FsPath(settings.heldout_data_dir)
    for candidate in (
        FsPath(__file__).resolve().parents[2] / "data",
        FsPath(__file__).resolve().parents[1] / "data",
    ):
        if candidate.is_dir():
            return candidate
    return FsPath(__file__).resolve().parents[2] / "data"


def _build_adaption_client(request: Request) -> AdaptionClient:
    settings: Settings = request.app.state.settings
    env = settings.adaption_env()
    data_dir = _data_dir(settings)
    manifest_path = data_dir / "adaption_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else None
    return AdaptionClient.from_env(env, manifest=manifest, transport=request.app.state.adaption_transport)


def _benchmark_report_to_response(report: dict[str, Any]) -> BenchmarkResponse:
    systems = report["systems"]
    primary_key = "fine_tuned" if "fine_tuned" in systems else next(iter(systems))
    primary = systems[primary_key]
    m = primary["metrics"]

    cat_acc = float(m["category_accuracy"]["value"] or 0.0)
    cit_acc = float(m["statutory_citation_accuracy"]["value"] or 0.0)
    dpdp_rec = float(m["dpdp_section_6_4_recall"]["value"] or 0.0)
    median_lat = float(primary["latency_ms"]["median"] or 0.0)
    max_lat = float(primary["latency_ms"]["max"] or 0.0)

    cm = primary["confusion_matrix"]
    per_clause: dict[str, dict[str, float]] = {}
    matrix = cm["matrix"]
    for idx, label in enumerate(cm["labels"]):
        tp = float(matrix[idx][idx])
        fp = float(sum(matrix[r][idx] for r in range(len(matrix)) if r != idx))
        fn = float(sum(matrix[idx][c] for c in range(len(matrix)) if c != idx) + cm["invalid_or_error_by_gold"][idx])
        prec = tp / (tp + fp) if (tp + fp) else 0.0
        rec = tp / (tp + fn) if (tp + fn) else 0.0
        per_clause[str(idx)] = {
            "label": idx,
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": round(prec, 4),
            "recall": round(rec, 4),
        }

    return BenchmarkResponse(
        run_id=str(uuid.uuid4()),
        created_at=datetime.now(UTC),
        engine=primary_key,
        model=primary["model_id"],
        n_cases=int(report["heldout"]["n"]),
        precision=round(cit_acc, 5),
        recall=round(dpdp_rec, 5),
        f1=round(cat_acc, 5),
        mean_latency_ms=round(median_lat, 3),
        p95_latency_ms=round(max_lat, 3),
        per_clause=per_clause,
        cases=[],
        heldout=report["heldout"],
        systems={
            key: {
                "display_name": val["display_name"],
                "model_id": val["model_id"],
                "metrics": val["metrics"],
                "confusion_matrix": val["confusion_matrix"],
                "latency_ms": val["latency_ms"],
            }
            for key, val in systems.items()
        },
        qualitative=report.get("qualitative", {}),
        notes=report.get("notes", []),
    )


# ----------------------------------------------------------------------------- routes


AuditIdParam = Annotated[str, Path(pattern=AUDIT_ID_PATTERN, description="Audit identifier, e.g. qc-497")]
ScreenIndexParam = Annotated[int, Path(ge=0, le=63, description="Zero-based screen index")]
RefreshParam = Annotated[bool, Query(description="Re-run instead of returning the latest stored run")]
DownloadParam = Annotated[bool, Query(description="Send as an attachment")]
FilesParam = Annotated[list[UploadFile], File(description="2-6 sequential PNG/JPEG/WebP screenshots, or one MP4 recording")]
TitleParam = Annotated[str | None, Form(max_length=160)]


def _register_routes(app: FastAPI) -> None:

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        return {"service": "consent-forensics-api", "version": __version__, "docs": "/docs", "health": "/health"}

    async def _health_payload(request: Request) -> HealthResponse:
        settings: Settings = request.app.state.settings
        store: EvidenceStore = request.app.state.store
        extractor: ExtractionService = request.app.state.extractor
        reachable = await store.ping()
        return HealthResponse(
            status="ok" if reachable else "degraded",
            version=__version__,
            environment=settings.app_env,
            storage_backend=store.backend_name,
            storage_reachable=reachable,
            vlm_configured=extractor.gemini is not None,
            vlm_model=settings.gemini_model if extractor.gemini is not None else None,
            adaption_configured=settings.adaption_enabled,
            adaption_model=settings.adaption_model_id or (settings.base_llm_model_id or (settings.gemini_model if settings.gemini_enabled else None)),
            presets_ready=request.app.state.presets_ready.is_set() and not request.app.state.presets_error,
            time_utc=datetime.now(UTC),
        )

    @app.get("/health", response_model=HealthResponse, tags=["ops"])
    async def health(request: Request) -> HealthResponse:
        return await _health_payload(request)

    @app.get("/api/health", response_model=HealthResponse, tags=["ops"], include_in_schema=False)
    async def api_root_health(request: Request) -> HealthResponse:
        return await _health_payload(request)

    @app.get("/api/v1/health", response_model=HealthResponse, tags=["ops"])
    async def api_health(request: Request) -> HealthResponse:
        return await _health_payload(request)

    @app.get("/api/v1/cases/presets", response_model=list[PresetSummary], tags=["cases"], responses=ERROR_RESPONSES)
    async def list_presets(request: Request) -> list[PresetSummary]:
        await _await_presets(request)
        base = _base_url(request)
        audits = {a.response.audit_id: a for a in await request.app.state.store.list_reference_audits()}
        out = []
        for spec in PRESETS:
            stored = audits.get(spec.id)
            if stored is None:
                continue
            r = stored.response
            out.append(PresetSummary(
                id=spec.id,
                title=spec.title,
                sector=spec.sector,
                description=spec.description,
                headline_clauses=list(spec.headline_clauses),
                detected_clauses=sorted({v.clause_id for v in r.violations}),
                dpdp_sections=["6(4)"] if any(v.dpdp_citation for v in r.violations) else [],
                choice_asymmetry_index=r.choice_asymmetry_index,
                price_drift_inr=r.price_drift_inr,
                initial_price_inr=r.initial_price_inr,
                final_price_inr=r.final_price_inr,
                accept_clicks=r.accept_clicks,
                decline_clicks=r.decline_clicks,
                frame_count=len(r.screens),
                thumbnail_url=base + r.frames[0].annotated_image_url,
                audit_url=f"{base}/api/v1/audits/{spec.id}",
                dossier_pdf_url=base + r.dossier_pdf_url,
            ))
        return out

    @app.get("/api/v1/cases/sample-bundle.zip", tags=["cases"], response_class=Response, responses=ERROR_RESPONSES)
    async def sample_bundle_zip(request: Request) -> Response:
        import io
        import zipfile

        try:
            data = await asyncio.to_thread(render_sample_bundle_zip)
        except Exception:
            log.warning("sample_bundle.render_fallback", exc_info=True)
            stored = await request.app.state.store.get_audit("qc-497")
            if stored is None:
                raise
            names = [
                "01-base-cart-450.png",
                "02-checkout-preticketed-donation-452.png",
                "03-payment-hidden-fees-497.png",
            ]
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                for idx, filename in enumerate(names):
                    frame_bytes = await request.app.state.store.get_object(stored.frame_paths[idx])
                    if frame_bytes:
                        zf.writestr(filename, frame_bytes)
            data = buf.getvalue()
        digest = hashlib.sha256(data).hexdigest()
        return _binary(
            request,
            data,
            "application/zip",
            etag=digest,
            cache="public, max-age=3600",
            headers={
                "Content-Disposition": 'attachment; filename="consent-forensics-sample-checkout.zip"',
                "X-Content-SHA256": digest,
            },
        )

    @app.get("/api/v1/audits", response_model=AuditListResponse, tags=["audits"], responses=ERROR_RESPONSES)
    async def list_audits(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
        include_presets: Annotated[bool, Query()] = True,
    ) -> AuditListResponse:
        await _await_presets(request)
        base = _base_url(request)
        rows, total = await request.app.state.store.list_audits(
            limit=limit, offset=offset, include_presets=include_presets
        )
        items: list[AuditSummary] = []
        for row in rows:
            aid = str(row["id"])
            frames = row.get("audit_frames") or []
            violations = row.get("detected_violations") or []
            created_at = row["created_at"]
            if isinstance(created_at, str):
                created_at = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            items.append(
                AuditSummary(
                    audit_id=aid,
                    session_title=str(row["session_title"]),
                    input_type=row["input_type"],
                    is_reference_case=bool(row.get("is_reference_case")),
                    created_at=created_at,
                    choice_asymmetry_index=float(row["choice_asymmetry_index"]),
                    accept_clicks=int(row["accept_clicks"]),
                    decline_clicks=int(row["decline_clicks"]),
                    price_drift_inr=float(row.get("price_drift_inr") or 0.0),
                    initial_price_inr=float(row["initial_price_inr"]) if row.get("initial_price_inr") is not None else None,
                    final_price_inr=float(row["final_price_inr"]) if row.get("final_price_inr") is not None else None,
                    violation_count=len(violations),
                    detected_clauses=sorted({int(v["clause_id"]) for v in violations}),
                    frame_count=len(frames),
                    thumbnail_url=f"{base}/api/v1/audits/{aid}/frames/0/annotated.png",
                    audit_url=f"{base}/api/v1/audits/{aid}",
                    dossier_pdf_url=f"{base}/api/v1/audits/{aid}/dossier.pdf",
                )
            )
        return AuditListResponse(items=items, total=total, limit=limit, offset=offset)

    @app.post(
        "/api/v1/audits/analyze",
        response_model=AuditResponseSchema,
        status_code=status.HTTP_201_CREATED,
        tags=["audits"],
        responses=ERROR_RESPONSES,
    )
    @app.post(
        "/api/analyze",
        response_model=AuditResponseSchema,
        status_code=status.HTTP_201_CREATED,
        tags=["audits"],
        include_in_schema=False,
        responses=ERROR_RESPONSES,
    )
    async def analyze(
        request: Request,
        files: FilesParam,
        session_title: TitleParam = None,
    ) -> AuditResponseSchema:
        settings: Settings = request.app.state.settings
        extractor: ExtractionService = request.app.state.extractor
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        client_key = forwarded or (request.client.host if request.client else "unknown")
        retry_after = await request.app.state.analyze_limiter.check(client_key)
        if retry_after is not None:
            raise AppError(
                429,
                "RATE_LIMITED",
                f"Too many analysis requests from this address. Retry in {retry_after}s.",
                headers={"Retry-After": str(retry_after)},
            )
        declared = int(request.headers.get("content-length") or 0)
        if declared > settings.max_images * settings.max_image_bytes + settings.max_video_bytes:
            raise AppError(413, "REQUEST_TOO_LARGE", "The upload exceeds the maximum request size.")
        if not extractor.available:
            raise ExtractionUnavailableError(
                "Live analysis needs a vision model: set GEMINI_API_KEY. The reference case studies remain available."
            )
        llm_client = _build_adaption_client(request)
        try:
            async with request.app.state.analysis_slots:
                started = time.perf_counter()
                ingest = await ingest_uploads(files, settings)
                screens, engine = await extractor.extract_all(ingest.frames)
                audit_id = f"aud-{uuid.uuid4().hex[:24]}"
                default_title = "Screen recording" if ingest.input_type == "video" else "Screenshot sequence"
                stored = await finalize_audit(
                    request.app.state.store,
                    audit_id=audit_id,
                    session_title=(session_title or "").strip() or f"{default_title} · {len(ingest.frames)} screens",
                    input_type=ingest.input_type,
                    frames=ingest.frames,
                    screens=screens,
                    extraction_engine=engine,
                    llm_client=llm_client,
                )
                log.info(
                    "audit.created",
                    extra={
                        "audit_id": audit_id,
                        "input_type": ingest.input_type,
                        "frames": len(ingest.frames),
                        "engine": engine,
                        "cai": stored.response.choice_asymmetry_index,
                        "violations": len(stored.response.violations),
                        "duration_ms": round((time.perf_counter() - started) * 1000),
                    },
                )
        finally:
            await llm_client.aclose()
        return _absolute(stored.response, _base_url(request))

    @app.get("/api/v1/audits/{audit_id}", response_model=AuditResponseSchema, tags=["audits"], responses=ERROR_RESPONSES)
    async def get_audit(request: Request, audit_id: AuditIdParam) -> AuditResponseSchema:
        if audit_id in PRESETS_BY_ID:
            await _await_presets(request)
        stored = await _load(request, audit_id)
        return _absolute(stored.response, _base_url(request))

    @app.get(
        "/api/v1/audits/{audit_id}/dossier.pdf",
        tags=["audits"],
        responses={200: {"content": {"application/pdf": {}}}, **ERROR_RESPONSES},
        response_class=Response,
    )
    async def get_dossier(
        request: Request,
        audit_id: AuditIdParam,
        download: DownloadParam = False,
    ) -> Response:
        if audit_id in PRESETS_BY_ID:
            await _await_presets(request)
        stored = await _load(request, audit_id)
        pdf = await request.app.state.store.get_object(stored.dossier_path) if stored.dossier_path else None
        if pdf is None:
            log.warning("dossier.regenerating", extra={"audit_id": audit_id})
            pdf = await regenerate_dossier(request.app.state.store, stored)
        digest = hashlib.sha256(pdf).hexdigest()
        disposition = "attachment" if download else "inline"
        return _binary(
            request, pdf, "application/pdf", etag=digest, cache="private, max-age=300",
            headers={
                "Content-Disposition": f'{disposition}; filename="ccpa-dossier-{audit_id}.pdf"',
                "X-Content-SHA256": digest,
            },
        )

    async def _frame(request: Request, audit_id: str, screen_index: int, annotated: bool) -> Response:
        if audit_id in PRESETS_BY_ID:
            await _await_presets(request)
        stored = await _load(request, audit_id)
        paths = stored.annotated_paths if annotated else stored.frame_paths
        if screen_index not in paths:
            raise AppError(404, "FRAME_NOT_FOUND", f"Audit '{audit_id}' has no frame {screen_index}.")
        data = await request.app.state.store.get_object(paths[screen_index])
        if data is None:
            raise AppError(404, "FRAME_NOT_FOUND", "The frame object is missing from the evidence store.")
        frame_sha = stored.response.screens[screen_index].sha256_hash
        etag = hashlib.sha256(data).hexdigest() if annotated else frame_sha
        return _binary(
            request, data, "image/png", etag=etag, cache="public, max-age=31536000, immutable",
            headers={"X-Content-SHA256": etag},
        )

    @app.get("/api/v1/audits/{audit_id}/frames/{screen_index}.png", tags=["audits"], response_class=Response,
             responses={200: {"content": {"image/png": {}}}, 404: {"model": ErrorResponse}})
    async def get_frame(request: Request, audit_id: AuditIdParam, screen_index: ScreenIndexParam) -> Response:
        return await _frame(request, audit_id, screen_index, annotated=False)

    @app.get("/api/v1/audits/{audit_id}/frames/{screen_index}/annotated.png", tags=["audits"], response_class=Response,
             responses={200: {"content": {"image/png": {}}}, 404: {"model": ErrorResponse}})
    async def get_annotated_frame(request: Request, audit_id: AuditIdParam, screen_index: ScreenIndexParam) -> Response:
        return await _frame(request, audit_id, screen_index, annotated=True)

    @app.get("/api/v1/metrics/adaption-benchmark", response_model=BenchmarkResponse, tags=["metrics"], responses=ERROR_RESPONSES)
    async def adaption_benchmark(
        request: Request,
        refresh: RefreshParam = False,
    ) -> BenchmarkResponse:
        store: EvidenceStore = request.app.state.store
        settings: Settings = request.app.state.settings
        if not refresh:
            latest = await store.latest_benchmark()
            if latest is not None:
                return latest

        data_dir = _data_dir(settings)
        try:
            lock = generate_dataset.verify_heldout_lock(data_dir)
        except generate_dataset.HeldoutLockError as exc:
            raise AppError(503, "BENCHMARK_UNAVAILABLE", f"Held-out split verification failed: {exc}") from exc
        records = generate_dataset.load_jsonl(data_dir / generate_dataset.HELDOUT_FILE)

        injected = request.app.state.benchmark_clients
        if not refresh and not injected:
            report_file = data_dir / "benchmark_report.json"
            if report_file.exists():
                disk_report = json.loads(report_file.read_text(encoding="utf-8"))
                if disk_report.get("heldout", {}).get("sha256") == lock["sha256"]:
                    run = _benchmark_report_to_response(disk_report)
                    await store.save_benchmark(run)
                    return run

        clients: dict[str, AdaptionClient] = {}
        owned: list[AdaptionClient] = []
        try:
            if injected:
                clients = dict(injected)
            else:
                manifest_path = data_dir / "adaption_manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else None
                env = settings.adaption_env()
                client_settings = ClientSettings.from_env(env)
                for system in ("base", "fine_tuned"):
                    try:
                        ep = (
                            EndpointConfig.base_from_env(env, manifest=manifest)
                            if system == "base"
                            else EndpointConfig.fine_tuned_from_env(env, manifest=manifest)
                        )
                    except AdaptionConfigError:
                        continue
                    c = AdaptionClient(ep, client_settings, transport=request.app.state.adaption_transport)
                    clients[system] = c
                    owned.append(c)

            if not clients:
                report_file = data_dir / "benchmark_report.json"
                if report_file.exists():
                    disk_report = json.loads(report_file.read_text(encoding="utf-8"))
                    if disk_report.get("heldout", {}).get("sha256") == lock["sha256"]:
                        run = _benchmark_report_to_response(disk_report)
                        await store.save_benchmark(run)
                        return run
                raise AppError(
                    503,
                    "BENCHMARK_UNAVAILABLE",
                    "Configure ADAPTION_API_KEY + ADAPTION_MODEL_ID (or BASE_LLM_MODEL_ID / GEMINI_API_KEY) "
                    "to run the held-out evaluation against data/heldout_test.jsonl.",
                )

            results = await evaluate_benchmark.run_benchmark(records, clients, concurrency=4)
            report = evaluate_benchmark.build_report(
                records,
                results,
                {name: c.endpoint.model_id for name, c in clients.items()},
                lock,
                example_limit=3,
            )
            run = _benchmark_report_to_response(report)
            await store.save_benchmark(run)
            return run
        finally:
            if owned:
                await asyncio.gather(*(c.aclose() for c in owned))


app = create_app()
