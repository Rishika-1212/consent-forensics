"""Directed state-transition graph G = (V, E) over extracted screens + forensic metrics.

V: one vertex per screen (index 0..n-1) plus a virtual terminal vertex (-1).
E: observed transitions between consecutive screens, in-screen opt-out
   self-loops (un-ticking a pre-selected add-on) and a terminal edge for the
   decisive control on the last screen.

Metrics (deterministic):
    accept_clicks           = sum(click_cost) over accept-path edges
    decline_clicks          = sum(click_cost) over decline transitions + opt-out loops
                              (when no decline journey was recorded, the consumer must
                              walk the accept path *and* opt out: accept_clicks + loops)
    click_depth_disparity   = decline_clicks - accept_clicks
    price_drift_inr         = round(final_price_inr - initial_price_inr, 2)
    choice_asymmetry_index  = 1 + 9 * (0.40*C + 0.35*V + 0.25*P), clamped to [1, 10]
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field

from ai_pipeline import adaption_client
from shared.ccpa_clauses import DPDP_SECTION_6_4, dpdp_citation, get_clause

from .schemas import (
    BoundingBox,
    CAIBreakdown,
    ScreenExtractionSchema,
    Severity,
    TransitionEdge,
    UIElementNode,
    ViolationFinding,
)

log = logging.getLogger("consent_forensics.graph")

GRAPH_ENGINE_ID = "state-graph/1.0.0"
TERMINAL = -1
WEIGHTS = {"click": 0.40, "visual": 0.35, "price": 0.25}
CAI_FORMULA = (
    "CAI = 1 + 9*(0.40*C + 0.35*V + 0.25*P); C = 1-exp(-max(0,decline-accept)/3); "
    "V = clamp(log2(VPR)/5,0,1) [0.5 if consent pre-set without a visible refusal]; "
    "P = max(1-exp(-(drift/initial)/0.05), 1-exp(-drift/500))"
)

_DECLINE_HINT = re.compile(
    r"(cancel|unsubscribe|revoke|withdraw|opt[\s-]?out|deactivate|close\s+account|delete\s+account|"
    r"end\s+membership|no,?\s*thanks|not\s+now|skip|decline|reject|don'?t)",
    re.IGNORECASE,
)

ACCEPT = adaption_client.ACCEPT
DECLINE = adaption_client.DECLINE
OPT_OUT_TYPES = {"checkbox", "toggle", "consent_request"}


def _el(e: UIElementNode) -> dict:
    return e.model_dump(mode="json")


def _prominence(e: UIElementNode) -> float:
    return adaption_client.prominence(_el(e))


def _accept_controls(screen: ScreenExtractionSchema) -> list[UIElementNode]:
    return [e for e in screen.elements if e.element_type == ACCEPT]


def _decline_controls(screen: ScreenExtractionSchema) -> list[UIElementNode]:
    return [
        e
        for e in screen.elements
        if e.element_type == DECLINE
        or (e.element_type in ("text_link", "close_button") and _DECLINE_HINT.search(e.label))
    ]


def _continues_decline(screen: ScreenExtractionSchema) -> bool:
    return bool(_decline_controls(screen)) or bool(_DECLINE_HINT.search(screen.screen_label))


def _extra_cost(screen: ScreenExtractionSchema) -> int:
    """Interactions beyond the click itself: a mandatory survey, offline instructions."""
    survey = 1 if any(e.element_type == "radio" and not e.is_pre_ticked for e in screen.elements) else 0
    offline = sum(
        1
        for e in screen.elements
        if e.element_type == "instruction_step" and adaption_client.OFFLINE_STEP_PATTERN.search(e.label)
    )
    return survey + offline


def _price_delta(a: ScreenExtractionSchema, b: ScreenExtractionSchema) -> float:
    if a.step_total_inr is None or b.step_total_inr is None:
        return 0.0
    return round(b.step_total_inr - a.step_total_inr, 2)


def _pick_decline(controls: list[UIElementNode]) -> UIElementNode:
    explicit = [c for c in controls if _DECLINE_HINT.search(c.label)]
    return (explicit or controls)[0]


def _line_item_amount(screen: ScreenExtractionSchema, label: str) -> float:
    want = adaption_client.tokens(label)
    for item in screen.line_items:
        have = adaption_client.tokens(item.label)
        if have and len(want & have) / len(have) >= 0.5:
            return item.amount_inr
    m = re.search(r"₹\s*([0-9][0-9,]*(?:\.[0-9]+)?)", label)
    return float(m.group(1).replace(",", "")) if m else 0.0


# ----------------------------------------------------------------------------- graph


@dataclass(slots=True)
class StateTransitionGraph:
    vertices: list[ScreenExtractionSchema]
    edges: list[TransitionEdge] = field(default_factory=list)

    @property
    def vertex_ids(self) -> list[int]:
        return [s.screen_index for s in self.vertices] + [TERMINAL]

    def adjacency(self) -> dict[int, list[int]]:
        adj: dict[int, list[int]] = {v: [] for v in self.vertex_ids}
        for e in self.edges:
            adj[e.source_index].append(e.target_index)
        return adj

    def accept_edges(self) -> list[TransitionEdge]:
        return [e for e in self.edges if e.is_accept_path]

    def decline_transitions(self) -> list[TransitionEdge]:
        return [e for e in self.edges if not e.is_accept_path and e.source_index != e.target_index]

    def opt_out_loops(self) -> list[TransitionEdge]:
        return [e for e in self.edges if not e.is_accept_path and e.source_index == e.target_index]


def infer_edges(screens: list[ScreenExtractionSchema]) -> list[TransitionEdge]:
    """Infer the click path between consecutive screens from the extracted controls."""
    edges: list[TransitionEdge] = []
    prev_accept = True
    for i in range(len(screens) - 1):
        src, dst = screens[i], screens[i + 1]
        accepts, declines = _accept_controls(src), _decline_controls(src)
        delta = _price_delta(src, dst)
        if declines and (not accepts or _continues_decline(dst)):
            ctrl = _pick_decline(declines)
            edges.append(TransitionEdge(
                source_index=i, target_index=i + 1, action_label=ctrl.label, is_accept_path=False,
                click_cost=1 + _extra_cost(src), price_delta_inr=delta,
            ))
            prev_accept = False
        elif accepts:
            ctrl = max(accepts, key=_prominence)
            edges.append(TransitionEdge(
                source_index=i, target_index=i + 1, action_label=ctrl.label, is_accept_path=True,
                click_cost=1, price_delta_inr=delta,
            ))
            prev_accept = True
        else:
            edges.append(TransitionEdge(
                source_index=i, target_index=i + 1,
                action_label="Navigate to next screen (no explicit control detected)",
                is_accept_path=prev_accept, click_cost=1, price_delta_inr=delta,
            ))

    for screen in screens:
        for e in screen.elements:
            if e.is_pre_ticked and e.element_type in OPT_OUT_TYPES and not adaption_client.is_mandatory(_el(e)):
                amount = _line_item_amount(screen, e.label)
                edges.append(TransitionEdge(
                    source_index=screen.screen_index, target_index=screen.screen_index,
                    action_label=f"Untick: {e.label}"[:300], is_accept_path=False,
                    click_cost=1, price_delta_inr=-abs(amount),
                ))

    last = screens[-1]
    accepts, declines = _accept_controls(last), _decline_controls(last)
    transitions = [e for e in edges if e.source_index != e.target_index]
    last_was_decline = bool(transitions) and not transitions[-1].is_accept_path
    if declines and (last_was_decline or not accepts):
        ctrl = _pick_decline(declines)
        edges.append(TransitionEdge(
            source_index=last.screen_index, target_index=TERMINAL, action_label=ctrl.label,
            is_accept_path=False, click_cost=1 + _extra_cost(last), price_delta_inr=0.0,
        ))
    elif accepts:
        ctrl = max(accepts, key=_prominence)
        edges.append(TransitionEdge(
            source_index=last.screen_index, target_index=TERMINAL, action_label=ctrl.label,
            is_accept_path=True, click_cost=1, price_delta_inr=0.0,
        ))
    return edges


# ----------------------------------------------------------------------------- metrics


@dataclass(slots=True)
class GraphMetrics:
    accept_clicks: int
    decline_clicks: int
    click_depth_disparity: int
    initial_price_inr: float | None
    final_price_inr: float | None
    price_drift_inr: float
    visual_prominence_ratio: float | None
    choice_asymmetry_index: float
    breakdown: CAIBreakdown

    def as_dict(self) -> dict:
        return {
            "accept_clicks": self.accept_clicks,
            "decline_clicks": self.decline_clicks,
            "click_depth_disparity": self.click_depth_disparity,
            "initial_price_inr": self.initial_price_inr,
            "final_price_inr": self.final_price_inr,
            "price_drift_inr": self.price_drift_inr,
            "visual_prominence_ratio": self.visual_prominence_ratio,
            "choice_asymmetry_index": self.choice_asymmetry_index,
        }


def _screen_price(screen: ScreenExtractionSchema) -> float | None:
    if screen.step_total_inr is not None:
        return screen.step_total_inr
    if screen.line_items:
        return round(sum(max(i.amount_inr, 0.0) for i in screen.line_items), 2)
    return None


def compute_metrics(graph: StateTransitionGraph) -> GraphMetrics:
    accept_clicks = sum(e.click_cost for e in graph.accept_edges())
    loops = sum(e.click_cost for e in graph.opt_out_loops())
    declines = graph.decline_transitions()
    decline_clicks = (sum(e.click_cost for e in declines) + loops) if declines else (accept_clicks + loops)
    disparity = decline_clicks - accept_clicks

    prices = [p for p in (_screen_price(s) for s in graph.vertices) if p is not None]
    initial = prices[0] if prices else None
    final = prices[-1] if prices else None
    drift = round(final - initial, 2) if prices else 0.0

    ratios = []
    for s in graph.vertices:
        accepts, decl = _accept_controls(s), [e for e in s.elements if e.element_type == DECLINE]
        if accepts and decl:
            a = max(_prominence(e) for e in accepts)
            d = max(_prominence(e) for e in decl)
            ratios.append(a / max(d, 1e-9))
    vpr = round(max(ratios), 3) if ratios else None

    c = 1.0 - math.exp(-max(0, disparity) / 3.0)
    if vpr is not None:
        v = min(1.0, max(0.0, math.log2(max(vpr, 1.0)) / 5.0))
    else:
        preset_consent = any(
            e.is_pre_ticked or e.element_type == "mandatory_consent" for s in graph.vertices for e in s.elements
        )
        v = 0.5 if preset_consent else 0.0
    if drift > 0:
        absolute = 1.0 - math.exp(-drift / 500.0)
        relative = 1.0 - math.exp(-(drift / initial) / 0.05) if initial else 0.0
        p = max(absolute, relative)
    else:
        p = 0.0
    score = WEIGHTS["click"] * c + WEIGHTS["visual"] * v + WEIGHTS["price"] * p
    cai = round(min(10.0, max(1.0, 1.0 + 9.0 * score)), 2)
    breakdown = CAIBreakdown(
        click_component=round(c, 4),
        visual_component=round(v, 4),
        price_component=round(p, 4),
        weights=dict(WEIGHTS),
        visual_prominence_ratio=vpr,
        formula=CAI_FORMULA,
    )
    return GraphMetrics(
        accept_clicks=accept_clicks,
        decline_clicks=decline_clicks,
        click_depth_disparity=disparity,
        initial_price_inr=initial,
        final_price_inr=final,
        price_drift_inr=drift,
        visual_prominence_ratio=vpr,
        choice_asymmetry_index=cai,
        breakdown=breakdown,
    )


# ----------------------------------------------------------------------------- analysis


@dataclass(slots=True)
class ForensicAnalysis:
    graph: StateTransitionGraph
    metrics: GraphMetrics
    violations: list[ViolationFinding]
    summary_en: str
    summary_hi: str
    classifier_engine: str
    classifier_latency_ms: float


def _severity_label(score: int) -> Severity:
    if score >= 9:
        return "critical"
    if score >= 7:
        return "high"
    if score >= 4:
        return "medium"
    return "low"


def _to_violation(raw: dict) -> ViolationFinding:
    clause = get_clause(int(raw["clause_id"]))
    bbox = None
    if raw.get("bbox"):
        try:
            bbox = BoundingBox.model_validate(raw["bbox"])
        except ValueError:
            log.warning("graph.violation_bbox_dropped", extra={"clause_id": clause.clause_id})
    dpdp = dpdp_citation(raw["dpdp_section"]) if raw.get("dpdp_section") else None
    return ViolationFinding(
        clause_id=clause.clause_id,
        category=clause.title,
        ccpa_citation=clause.official_citation,
        dpdp_citation=dpdp,
        severity=raw["severity"],
        confidence=float(raw["confidence"]),
        frame_index=int(raw["frame_index"]),
        plain_english=raw["plain_english"],
        hindi_summary=raw["hindi_summary"],
        bbox=bbox,
    )


def _fallback_bbox_for_clause(screens: list[ScreenExtractionSchema], clause_id: int) -> tuple[int, BoundingBox | None]:
    if clause_id in (2, 4):
        for s in screens:
            for e in s.elements:
                if e.is_pre_ticked or e.element_type == "mandatory_consent":
                    return s.screen_index, e.bbox
    if clause_id in (3, 5, 6):
        for s in reversed(screens):
            for e in s.elements:
                if e.element_type in (DECLINE, "text_link"):
                    return s.screen_index, e.bbox
    if clause_id in (7, 8):
        for s in reversed(screens):
            for e in s.elements:
                if e.element_type in ("fee_line", "price_text"):
                    return s.screen_index, e.bbox
    last = screens[-1]
    return last.screen_index, (last.elements[0].bbox if last.elements else None)


def _merge_llm_with_local(
    screens: list[ScreenExtractionSchema],
    local: adaption_client.ClassificationResult,
    llm_result: adaption_client.ViolationClassification,
) -> tuple[list[ViolationFinding], str, str]:
    """Combine authoritative Adaption/LLM classification with pixel-level bboxes."""
    violations = [_to_violation(f) for f in local.findings]

    if not llm_result.is_violation and not violations:
        return [], llm_result.plain_english_explanation, llm_result.hindi_consumer_summary

    if llm_result.is_violation:
        matched = [v for v in violations if v.clause_id == llm_result.clause_id]
        clause = get_clause(llm_result.clause_id)
        if matched:
            primary = matched[0]
            updated = primary.model_copy(
                update={
                    "confidence": round(float(llm_result.confidence), 3),
                    "dpdp_citation": llm_result.dpdp_citation or primary.dpdp_citation,
                }
            )
            violations = [updated if v is primary else v for v in violations]
        else:
            frame_idx, bbox = _fallback_bbox_for_clause(screens, llm_result.clause_id)
            violations.insert(
                0,
                ViolationFinding(
                    clause_id=clause.clause_id,
                    category=clause.name,
                    ccpa_citation=clause.official_citation,
                    dpdp_citation=llm_result.dpdp_citation
                    if (llm_result.dpdp_citation == DPDP_SECTION_6_4.official_citation and clause.dpdp_section_6_4_relevant)
                    else None,
                    severity=_severity_label(llm_result.severity),
                    confidence=round(float(llm_result.confidence), 3),
                    frame_index=frame_idx,
                    plain_english=llm_result.plain_english_explanation,
                    hindi_summary=llm_result.hindi_consumer_summary,
                    bbox=bbox,
                ),
            )
    return violations, local.summary_en or llm_result.plain_english_explanation, local.summary_hi or llm_result.hindi_consumer_summary


async def analyze_async(
    screens: list[ScreenExtractionSchema],
    *,
    extraction_engine: str,
    audit_id: str | None = None,
    llm_client: adaption_client.AdaptionClient | None = None,
) -> ForensicAnalysis:
    """Build G = (V, E), compute deterministic metrics, and run Adaption/LLM + localization."""
    if not screens:
        raise ValueError("at least one screen is required")
    graph = StateTransitionGraph(vertices=screens, edges=infer_edges(screens))
    metrics = compute_metrics(graph)
    screen_dicts = [s.model_dump(mode="json") for s in screens]
    edge_dicts = [e.model_dump(mode="json") for e in graph.edges]
    metric_dict = metrics.as_dict()

    local = adaption_client.localize_findings(
        screen_dicts, edge_dicts, metric_dict, extraction_engine=extraction_engine
    )

    if llm_client is not None:
        state_graph, metrics_payload = adaption_client.screens_to_graph_and_metrics(
            screen_dicts, edge_dicts, metric_dict
        )
        try:
            outcome = await llm_client.classify_detailed(state_graph, metrics_payload, flow_id=audit_id)
        except adaption_client.AdaptionError as exc:
            log.warning(
                "graph.classifier_fallback_to_local",
                extra={"audit_id": audit_id, "reason": str(exc)[:300]},
            )
            violations = [_to_violation(f) for f in local.findings]
            summary_en, summary_hi = local.summary_en, local.summary_hi
            classifier_engine = f"{local.engine} (fallback)"
            latency_ms = local.latency_ms
        else:
            if outcome.classification is None:
                log.warning(
                    "graph.classifier_invalid_fallback",
                    extra={"audit_id": audit_id, "errors": outcome.validation_errors[:3]},
                )
                violations = [_to_violation(f) for f in local.findings]
                summary_en, summary_hi = local.summary_en, local.summary_hi
                classifier_engine = f"{local.engine} (fallback)"
                latency_ms = outcome.latency_ms
            else:
                violations, summary_en, summary_hi = _merge_llm_with_local(screens, local, outcome.classification)
                classifier_engine = f"{outcome.endpoint_role}:{outcome.model_id}"
                latency_ms = outcome.latency_ms
    else:
        violations = [_to_violation(f) for f in local.findings]
        summary_en, summary_hi = local.summary_en, local.summary_hi
        classifier_engine = local.engine
        latency_ms = local.latency_ms

    log.info(
        "graph.analysis_complete",
        extra={
            "screens": len(screens),
            "edges": len(graph.edges),
            "cai": metrics.choice_asymmetry_index,
            "violations": len(violations),
            "classifier": classifier_engine,
            "classifier_ms": latency_ms,
        },
    )
    return ForensicAnalysis(
        graph=graph,
        metrics=metrics,
        violations=violations,
        summary_en=summary_en,
        summary_hi=summary_hi,
        classifier_engine=classifier_engine,
        classifier_latency_ms=latency_ms,
    )


def analyze(screens: list[ScreenExtractionSchema], *, extraction_engine: str) -> ForensicAnalysis:
    """Synchronous deterministic graph + localization analysis (used in unit tests/seeders)."""
    if not screens:
        raise ValueError("at least one screen is required")
    graph = StateTransitionGraph(vertices=screens, edges=infer_edges(screens))
    metrics = compute_metrics(graph)
    local = adaption_client.localize_findings(
        [s.model_dump(mode="json") for s in screens],
        [e.model_dump(mode="json") for e in graph.edges],
        metrics.as_dict(),
        extraction_engine=extraction_engine,
    )
    violations = [_to_violation(f) for f in local.findings]
    return ForensicAnalysis(
        graph=graph,
        metrics=metrics,
        violations=violations,
        summary_en=local.summary_en,
        summary_hi=local.summary_hi,
        classifier_engine=local.engine,
        classifier_latency_ms=local.latency_ms,
    )
