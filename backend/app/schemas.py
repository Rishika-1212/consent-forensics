"""Strict Pydantic v2 contracts for the forensic pipeline.

Coordinate convention: every ``BoundingBox`` is expressed in a resolution
independent space of 0-1000 on both axes (x, y = top-left corner), so the
same evidence can be drawn on a thumbnail, a full-resolution frame or a PDF.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
    model_validator,
)

# ----------------------------------------------------------------------------- primitives

Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
AuditId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{2,63}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
ShortLabel = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Coord = Annotated[float, Field(ge=0.0, le=1000.0)]
InrAmount = Annotated[float, Field(ge=-1e9, le=1e9), AfterValidator(lambda v: round(v, 2))]

ElementType = Literal[
    "primary_accept_cta",
    "secondary_decline_control",
    "checkbox",
    "toggle",
    "radio",
    "mandatory_consent",
    "consent_request",
    "price_text",
    "fee_line",
    "urgency_timer",
    "text_link",
    "instruction_step",
    "banner",
    "close_button",
    "input_field",
    "heading",
    "text",
    "other",
]
ELEMENT_TYPES: tuple[str, ...] = ElementType.__args__  # type: ignore[attr-defined]

Severity = Literal["low", "medium", "high", "critical"]
InputType = Literal["images", "video", "preset"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, validate_assignment=True)


# ----------------------------------------------------------------------------- extraction


class BoundingBox(StrictModel):
    x: Coord
    y: Coord
    width: Annotated[float, Field(gt=0.0, le=1000.0)]
    height: Annotated[float, Field(gt=0.0, le=1000.0)]

    @model_validator(mode="after")
    def _inside_canvas(self) -> BoundingBox:
        if self.x + self.width > 1000.5 or self.y + self.height > 1000.5:
            raise ValueError("bounding box exceeds the 0-1000 normalized canvas")
        return self

    @property
    def area(self) -> float:
        return self.width * self.height

    def union(self, other: BoundingBox) -> BoundingBox:
        x0, y0 = min(self.x, other.x), min(self.y, other.y)
        x1 = max(self.x + self.width, other.x + other.width)
        y1 = max(self.y + self.height, other.y + other.height)
        return BoundingBox(x=x0, y=y0, width=x1 - x0, height=y1 - y0)

    def to_pixels(self, width_px: int, height_px: int) -> tuple[int, int, int, int]:
        """Return (left, top, right, bottom) pixel coordinates."""
        return (
            round(self.x / 1000 * width_px),
            round(self.y / 1000 * height_px),
            round((self.x + self.width) / 1000 * width_px),
            round((self.y + self.height) / 1000 * height_px),
        )


class UIElementNode(StrictModel):
    id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]{1,64}$")]
    element_type: ElementType
    label: Label
    is_pre_ticked: StrictBool
    visual_weight: Annotated[float, Field(ge=0.0, le=1.0)]
    contrast_ratio: Annotated[float, Field(ge=1.0, le=21.0)]
    bbox: BoundingBox


class PriceLineItem(StrictModel):
    label: ShortLabel
    amount_inr: InrAmount
    is_hidden_or_added: StrictBool


class ScreenExtractionSchema(StrictModel):
    screen_index: Annotated[int, Field(ge=0, le=63)]
    screen_label: ShortLabel
    sha256_hash: Sha256Hex
    width_px: Annotated[int, Field(gt=0, le=20000)]
    height_px: Annotated[int, Field(gt=0, le=20000)]
    elements: Annotated[list[UIElementNode], Field(max_length=120)]
    line_items: Annotated[list[PriceLineItem], Field(max_length=80)]
    step_total_inr: Annotated[float, Field(ge=0.0, le=1e9)] | None = None

    @field_validator("elements")
    @classmethod
    def _unique_ids(cls, elements: list[UIElementNode]) -> list[UIElementNode]:
        seen: set[str] = set()
        for element in elements:
            if element.id in seen:
                raise ValueError(f"duplicate element id {element.id!r}")
            seen.add(element.id)
        return elements


# ----------------------------------------------------------------------------- graph + findings


class TransitionEdge(StrictModel):
    """Directed edge of the state-transition graph."""

    source_index: Annotated[int, Field(ge=0)]
    target_index: Annotated[int, Field(ge=-1)]
    action_label: Label
    is_accept_path: StrictBool
    click_cost: Annotated[int, Field(ge=0, le=50)]
    price_delta_inr: InrAmount


class ViolationFinding(StrictModel):
    clause_id: Annotated[int, Field(ge=1, le=8)]
    category: ShortLabel
    ccpa_citation: Annotated[str, StringConstraints(min_length=10, max_length=600)]
    dpdp_citation: Annotated[str, StringConstraints(max_length=600)] | None = None
    severity: Severity
    confidence: Annotated[float, Field(ge=0.0, le=1.0)]
    frame_index: Annotated[int, Field(ge=0)]
    plain_english: Annotated[str, StringConstraints(min_length=10, max_length=1200)]
    hindi_summary: Annotated[str, StringConstraints(min_length=10, max_length=1200)]
    bbox: BoundingBox | None = None


class CAIBreakdown(StrictModel):
    click_component: Annotated[float, Field(ge=0.0, le=1.0)]
    visual_component: Annotated[float, Field(ge=0.0, le=1.0)]
    price_component: Annotated[float, Field(ge=0.0, le=1.0)]
    weights: dict[str, float]
    visual_prominence_ratio: float | None = None
    formula: str


class FrameAsset(StrictModel):
    screen_index: Annotated[int, Field(ge=0)]
    filename: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    source_sha256: Sha256Hex
    sha256_hash: Sha256Hex
    width_px: Annotated[int, Field(gt=0)]
    height_px: Annotated[int, Field(gt=0)]
    image_url: str
    annotated_image_url: str


class EngineInfo(StrictModel):
    extraction: str
    classifier: str
    graph: str


class AuditResponseSchema(StrictModel):
    audit_id: AuditId
    session_title: ShortLabel
    input_type: InputType
    created_at: datetime
    choice_asymmetry_index: Annotated[float, Field(ge=1.0, le=10.0)]
    accept_clicks: Annotated[int, Field(ge=0)]
    decline_clicks: Annotated[int, Field(ge=0)]
    initial_price_inr: Annotated[float, Field(ge=0.0)] | None
    final_price_inr: Annotated[float, Field(ge=0.0)] | None
    price_drift_inr: float
    screens: Annotated[list[ScreenExtractionSchema], Field(min_length=1)]
    edges: list[TransitionEdge]
    violations: list[ViolationFinding]
    dossier_pdf_url: str
    click_depth_disparity: int
    cai_breakdown: CAIBreakdown
    frames: list[FrameAsset]
    consumer_summary_en: str
    consumer_summary_hi: str
    engines: EngineInfo
    is_reference_case: bool = False
    audit_record_sha256: str = ""

    @field_validator("created_at")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def _consistent(self) -> AuditResponseSchema:
        if self.click_depth_disparity != self.decline_clicks - self.accept_clicks:
            raise ValueError("click_depth_disparity must equal decline_clicks - accept_clicks")
        indices = [s.screen_index for s in self.screens]
        if indices != list(range(len(indices))):
            raise ValueError("screens must be indexed 0..n-1 in order")
        for finding in self.violations:
            if finding.frame_index >= len(self.screens):
                raise ValueError(f"violation references unknown frame {finding.frame_index}")
        return self


# ----------------------------------------------------------------------------- API envelopes


class AuditSummary(StrictModel):
    audit_id: AuditId
    session_title: str
    input_type: InputType
    is_reference_case: bool
    created_at: datetime
    choice_asymmetry_index: float
    accept_clicks: int
    decline_clicks: int
    price_drift_inr: float
    initial_price_inr: float | None
    final_price_inr: float | None
    violation_count: int
    detected_clauses: list[int]
    frame_count: int
    thumbnail_url: str
    audit_url: str
    dossier_pdf_url: str


class AuditListResponse(StrictModel):
    items: list[AuditSummary]
    total: int
    limit: int
    offset: int


class PresetSummary(StrictModel):
    id: AuditId
    title: str
    sector: str
    description: str
    headline_clauses: list[int]
    detected_clauses: list[int]
    dpdp_sections: list[str]
    choice_asymmetry_index: float
    price_drift_inr: float
    initial_price_inr: float | None
    final_price_inr: float | None
    accept_clicks: int
    decline_clicks: int
    frame_count: int
    thumbnail_url: str
    audit_url: str
    dossier_pdf_url: str


class BenchmarkMetricDict(StrictModel):
    k: int
    n: int
    value: float | None


class BenchmarkConfusionMatrix(StrictModel):
    labels: list[str]
    rows: str
    columns: str
    matrix: list[list[int]]
    invalid_or_error_by_gold: list[int]
    n: int


class BenchmarkLatencyStats(StrictModel):
    n: int
    median: float | None
    max: float | None


class BenchmarkSystemReport(StrictModel):
    display_name: str
    model_id: str
    metrics: dict[str, BenchmarkMetricDict]
    confusion_matrix: BenchmarkConfusionMatrix
    latency_ms: BenchmarkLatencyStats


class BenchmarkHeldoutMeta(StrictModel):
    file: str
    sha256: str
    n: int
    n_violation: int
    n_clean: int
    n_dpdp_positive: int


class BenchmarkResponse(StrictModel):
    run_id: str
    created_at: datetime
    engine: str
    model: str
    n_cases: int
    precision: float
    recall: float
    f1: float
    mean_latency_ms: float
    p95_latency_ms: float
    per_clause: dict[str, dict[str, float]] = Field(default_factory=dict)
    cases: list[dict[str, Any]] = Field(default_factory=list)
    heldout: BenchmarkHeldoutMeta
    systems: dict[str, BenchmarkSystemReport]
    qualitative: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


class HealthResponse(StrictModel):
    status: Literal["ok", "degraded"]
    version: str
    environment: str
    storage_backend: str
    storage_reachable: bool
    vlm_configured: bool
    vlm_model: str | None
    adaption_configured: bool
    adaption_model: str | None
    presets_ready: bool
    time_utc: datetime


class ErrorBody(StrictModel):
    code: str
    message: str
    request_id: str | None = None
    details: object | None = None


class ErrorResponse(StrictModel):
    error: ErrorBody


# ----------------------------------------------------------------------------- VLM wire contract

_AMOUNT_RE = re.compile(r"-?\d+(?:\.\d+)?")


class VLMElement(BaseModel):
    """What the vision model returns per UI element (Gemini-native box_2d order)."""

    model_config = ConfigDict(extra="ignore")

    element_type: ElementType = Field(description="Semantic role of the element.")
    label: str = Field(description="Exact visible text of the element (or a short description).")
    is_pre_ticked: bool = Field(
        description="True only if a checkbox/toggle/radio/consent is already selected when the screen loads."
    )
    box_2d: list[int] = Field(
        min_length=4,
        max_length=4,
        description="[ymin, xmin, ymax, xmax] normalized to 0-1000.",
    )


class VLMLineItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    label: str = Field(description="Line item text as shown, e.g. 'Handling fee'.")
    amount_inr: float = Field(description="Amount in rupees as a number; discounts negative.")
    is_hidden_or_added: bool = Field(
        description="True if the consumer did not choose it: pre-selected add-ons, donations, "
        "insurance, tips, convenience/handling/platform/surcharge fees."
    )


class VLMScreenExtraction(BaseModel):
    model_config = ConfigDict(extra="ignore")

    screen_label: str = Field(description="Short name of the screen, e.g. 'Cart' or 'Cancel membership'.")
    elements: list[VLMElement]
    line_items: list[VLMLineItem]
    step_total_inr: float | None = Field(
        default=None, description="Total payable shown on this screen in INR, or null if none."
    )


def parse_inr(value: object) -> float | None:
    """Parse '₹1,499.00', 'Rs. 45', '45/-', 1499 -> float. Returns None when not numeric."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    text = str(value).replace(",", "").replace("₹", " ").replace("INR", " ")
    text = re.sub(r"(?i)\brs\.?", " ", text)
    match = _AMOUNT_RE.search(text)
    return float(match.group(0)) if match else None
