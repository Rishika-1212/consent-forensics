"""Shared audit finalisation used by live uploads and the reference-case seeder.

analyze graph -> build response -> annotate frames -> render dossier -> upload
objects -> persist relational rows (last, so rows only ever point at stored objects).
"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime

from ai_pipeline.adaption_client import AdaptionClient

from . import graph_engine
from .dossier_pdf import build_dossier_pdf
from .schemas import AuditResponseSchema, EngineInfo, FrameAsset, InputType, ScreenExtractionSchema
from .storage import (
    EvidenceStore,
    StoredAudit,
    annotated_object_path,
    api_dossier_url,
    api_frame_url,
    canonical_audit_digest,
    dossier_object_path,
    frame_object_path,
)
from .vision_ingestion import IngestedFrame, render_annotated_png


async def finalize_audit(
    store: EvidenceStore,
    *,
    audit_id: str,
    session_title: str,
    input_type: InputType,
    frames: list[IngestedFrame],
    screens: list[ScreenExtractionSchema],
    extraction_engine: str,
    llm_client: AdaptionClient | None = None,
    created_at: datetime | None = None,
    is_reference_case: bool = False,
    preset_version: str | None = None,
) -> StoredAudit:
    created_at = (created_at or datetime.now(UTC)).astimezone(UTC)
    analysis = await graph_engine.analyze_async(
        screens,
        extraction_engine=extraction_engine,
        audit_id=audit_id,
        llm_client=llm_client,
    )
    m = analysis.metrics
    response = AuditResponseSchema(
        audit_id=audit_id,
        session_title=session_title[:160],
        input_type=input_type,
        created_at=created_at,
        choice_asymmetry_index=m.choice_asymmetry_index,
        accept_clicks=m.accept_clicks,
        decline_clicks=m.decline_clicks,
        initial_price_inr=m.initial_price_inr,
        final_price_inr=m.final_price_inr,
        price_drift_inr=m.price_drift_inr,
        screens=screens,
        edges=analysis.graph.edges,
        violations=analysis.violations,
        dossier_pdf_url=api_dossier_url(audit_id),
        click_depth_disparity=m.click_depth_disparity,
        cai_breakdown=m.breakdown,
        frames=[
            FrameAsset(
                screen_index=f.index,
                filename=f.filename,
                source_sha256=f.source_sha256,
                sha256_hash=f.sha256,
                width_px=f.width,
                height_px=f.height,
                image_url=api_frame_url(audit_id, f.index),
                annotated_image_url=api_frame_url(audit_id, f.index, annotated=True),
            )
            for f in frames
        ],
        consumer_summary_en=analysis.summary_en,
        consumer_summary_hi=analysis.summary_hi,
        engines=EngineInfo(
            extraction=extraction_engine,
            classifier=analysis.classifier_engine,
            graph=graph_engine.GRAPH_ENGINE_ID,
        ),
        is_reference_case=is_reference_case,
    )
    digest = canonical_audit_digest(response)
    response = response.model_copy(update={"audit_record_sha256": digest})
    stored = StoredAudit(
        response=response,
        frame_paths={f.index: frame_object_path(audit_id, f.index, f.sha256) for f in frames},
        annotated_paths={f.index: annotated_object_path(audit_id, f.index) for f in frames},
        dossier_path=dossier_object_path(audit_id),
        dossier_sha256=None,
        preset_version=preset_version,
        audit_record_sha256=digest,
    )

    ordinals = list(enumerate(response.violations, start=1))

    def _render() -> tuple[dict[int, bytes], bytes]:
        annotated = {
            f.index: render_annotated_png(f.png_bytes, [(n, v) for n, v in ordinals if v.frame_index == f.index])
            for f in frames
        }
        pdf = build_dossier_pdf(
            response,
            {f.index: f.png_bytes for f in frames},
            audit_record_sha256=stored.audit_record_sha256,
            generated_at=created_at if is_reference_case else None,
        )
        return annotated, pdf

    annotated, pdf = await asyncio.to_thread(_render)
    stored.dossier_sha256 = hashlib.sha256(pdf).hexdigest()

    uploads = [store.put_object(stored.frame_paths[f.index], f.png_bytes, "image/png") for f in frames]
    uploads += [store.put_object(stored.annotated_paths[i], png, "image/png") for i, png in annotated.items()]
    uploads.append(store.put_object(stored.dossier_path, pdf, "application/pdf"))  # type: ignore[arg-type]
    await asyncio.gather(*uploads)
    await store.save_audit(stored)
    return stored


async def regenerate_dossier(store: EvidenceStore, stored: StoredAudit) -> bytes:
    """Rebuild a dossier from persisted evidence (used if the PDF object is missing)."""
    pngs: dict[int, bytes] = {}
    for index, path in stored.frame_paths.items():
        data = await store.get_object(path)
        if data is not None:
            pngs[index] = data
    pdf = await asyncio.to_thread(
        build_dossier_pdf,
        stored.response,
        pngs,
        audit_record_sha256=stored.audit_record_sha256,
        generated_at=stored.response.created_at if stored.response.is_reference_case else None,
    )
    if stored.dossier_path:
        await store.put_object(stored.dossier_path, pdf, "application/pdf")
    return pdf
