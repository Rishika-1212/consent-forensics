"""Unified Adaption inference client + deterministic graph evidence localizer.

Two complementary responsibilities live here:

1. **Model inference** (:class:`AdaptionClient`): sends a Directed State-Transition
   Graph and 22 Choice Asymmetry metrics to Adaption's production API
   (``https://api.prod.adaptionlabs.ai/api/v1`` — supporting both the Responses API
   ``/responses`` and OpenAI-compatible ``/chat/completions`` endpoints; routing to
   the fine-tuned Adaption model/stack when ``ADAPTION_MODEL_ID`` is set, or the
   configured base LLM / Gemini structured LLM endpoint when unset) and validates
   the reply strictly against :mod:`shared.ccpa_clauses`.

2. **Graph-evidence & bounding-box localization** (:func:`localize_findings`,
   :func:`screens_to_graph_and_metrics`): builds the 22-metric payload from
   ``ScreenExtractionSchema`` screens, maps detected CCPA Annexure 1 clauses
   (1-8) and DPDP Act, 2023 Section 6(4) onto concrete screen indices and
   bounding boxes, and generates Indian-rupee / Hindi consumer summaries.

Environment
-----------
``ADAPTION_BASE_URL``          Base URL of the Adaption inference API (default ``https://api.prod.adaptionlabs.ai/api/v1``).
``ADAPTION_API_KEY``           Bearer token for the Adaption API.
``ADAPTION_MODEL_ID``          Fine-tuned model or stack ID (e.g. ``stack/<slug>``).
                               When unset, falls back to ``BASE_LLM_MODEL_ID`` or Gemini.
``BASE_LLM_MODEL_ID``          Unadapted base model ID.
``BASE_LLM_BASE_URL``          Defaults to ``ADAPTION_BASE_URL``.
``BASE_LLM_API_KEY``           Defaults to ``ADAPTION_API_KEY``.
``GEMINI_API_KEY``             Used for structured LLM inference when neither
                               ``ADAPTION_MODEL_ID`` nor ``BASE_LLM_MODEL_ID`` is set.
``GEMINI_MODEL``               Gemini model for fallback inference (default ``gemini-2.5-flash``).
``ADAPTION_CHAT_PATH``         ``/responses`` or ``/chat/completions`` (auto-selected when unset).
``ADAPTION_STRUCTURED_OUTPUT`` ``json_schema`` | ``json_object`` (default) | ``none``.
``ADAPTION_CONNECT_TIMEOUT_S`` / ``ADAPTION_READ_TIMEOUT_S`` / ``ADAPTION_MAX_ATTEMPTS``
                               Transport tuning (defaults 5 s / 60 s / 4).
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import statistics
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Final, Literal, Mapping, Sequence

from urllib.parse import urlparse

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential, wait_random

from shared.ccpa_clauses import (
    ALL_LABEL_IDS,
    CCPA_ANNEXURE_1_CLAUSES,
    CCPA_CLAUSES,
    COMPLIANT_CATEGORY,
    COMPLIANT_CLAUSE_ID,
    DPDP_SECTION_6_4,
    NCH_CHANNELS,
    SUPPORTED_CLAUSE_IDS,
    InvalidClauseError,
    canonical_category,
    canonical_ccpa_citation,
    find_forbidden_references,
    validate_clause_id,
)

__all__ = [
    "DPDP_ASYMMETRY_THRESHOLD",
    "REQUIRED_METRIC_KEYS",
    "GEMINI_OPENAI_BASE_URL",
    "DEFAULT_GEMINI_INFERENCE_MODEL",
    "ENGINE_NAME",
    "ENGINE_VERSION",
    "ENGINE_ID",
    "ACCEPT",
    "DECLINE",
    "OFFLINE_STEP_PATTERN",
    "URGENCY_PATTERN",
    "SHAME_PATTERN",
    "PERMISSION_PATTERN",
    "MANDATORY_PATTERN",
    "AdaptionError",
    "AdaptionConfigError",
    "AdaptionAPIError",
    "AdaptionTimeoutError",
    "AdaptionTransportError",
    "InvalidInputError",
    "ResponseParseError",
    "ResponseValidationError",
    "DEFAULT_ADAPTION_BASE_URL",
    "normalize_adaption_base_url",
    "ClientSettings",
    "EndpointConfig",
    "ViolationClassification",
    "ClassificationOutcome",
    "AdaptionClient",
    "Finding",
    "ClassificationResult",
    "build_messages",
    "build_system_prompt",
    "build_user_payload",
    "classification_json_schema",
    "extract_json_object",
    "send_with_retries",
    "validate_classification_payload",
    "validate_state_graph",
    "validate_metrics",
    "format_inr",
    "tokens",
    "prominence",
    "is_mandatory",
    "localize_findings",
    "classify",
    "screens_to_graph_and_metrics",
    "evaluate",
]

logger = logging.getLogger("consent_forensics.adaption_client")

DEFAULT_ADAPTION_BASE_URL: Final[str] = "https://api.prod.adaptionlabs.ai/api/v1"
GEMINI_OPENAI_BASE_URL: Final[str] = "https://generativelanguage.googleapis.com/v1beta/openai"
DEFAULT_GEMINI_INFERENCE_MODEL: Final[str] = "gemini-2.5-flash"

ENGINE_NAME: Final[str] = "adaption-localizer"
ENGINE_VERSION: Final[str] = "1.0.0"
ENGINE_ID: Final[str] = f"{ENGINE_NAME}/{ENGINE_VERSION}"

#: Withdrawal-to-grant click ratio above which consent withdrawal is treated as
#: not "comparably easy" for the purposes of DPDP Act, 2023 — Section 6(4).
DPDP_ASYMMETRY_THRESHOLD: Final[float] = 2.0

#: Choice Asymmetry metrics every request must carry.
REQUIRED_METRIC_KEYS: Final[tuple[str, ...]] = (
    "opt_in_clicks",
    "opt_out_clicks",
    "opt_out_to_opt_in_ratio",
    "cancel_option_visibility",
    "consent_grant_clicks",
    "consent_withdrawal_clicks",
    "consent_withdrawal_ratio",
    "bundled_consent",
    "preselected_paid_addons",
    "preselected_addon_value_inr",
    "advertised_price_inr",
    "final_payable_inr",
    "late_disclosed_fees_inr",
    "late_disclosed_fee_labels",
    "countdown_timer_present",
    "countdown_resets_on_reload",
    "unverified_scarcity_claims",
    "decline_copy_guilt_tone",
    "accept_decline_visual_weight_ratio",
    "mandatory_unrelated_action",
    "advertised_offer_unavailable",
    "substitution_price_delta_inr",
)

_CLASSIFICATION_FIELDS: Final[tuple[str, ...]] = (
    "clause_id",
    "category",
    "ccpa_citation",
    "dpdp_citation",
    "severity",
    "confidence",
    "plain_english_explanation",
    "hindi_consumer_summary",
)

_DEVANAGARI: Final[re.Pattern[str]] = re.compile(r"[ऀ-ॿ]")
_MIN_DEVANAGARI_CHARS: Final[int] = 10
_MIN_EXPLANATION_CHARS: Final[int] = 20
_RETRYABLE_STATUS: Final[frozenset[int]] = frozenset({408, 409, 425, 429, 500, 502, 503, 504})

StructuredOutputMode = Literal["json_schema", "json_object", "none"]
EndpointRole = Literal["fine_tuned", "base"]


# --------------------------------------------------------------------------- errors


class AdaptionError(Exception):
    """Base class for every error raised by this module."""


class AdaptionConfigError(AdaptionError):
    """Required configuration is missing or malformed."""


class InvalidInputError(AdaptionError, ValueError):
    """The state-transition graph or metrics payload is malformed."""


class AdaptionTimeoutError(AdaptionError):
    """The endpoint did not answer within the configured timeout."""


class AdaptionTransportError(AdaptionError):
    """A network-level failure (DNS, connection reset, TLS)."""


class AdaptionAPIError(AdaptionError):
    """The endpoint returned an HTTP error status."""

    def __init__(self, status_code: int, body: str, *, retryable: bool) -> None:
        super().__init__(f"HTTP {status_code}: {body[:300]}")
        self.status_code = status_code
        self.body = body
        self.retryable = retryable


class ResponseParseError(AdaptionError):
    """The model reply could not be parsed into a JSON object."""

    def __init__(self, message: str, raw_text: str) -> None:
        super().__init__(message)
        self.raw_text = raw_text


class ResponseValidationError(AdaptionError):
    """The model reply parsed, but violates the statutory output contract."""

    def __init__(self, errors: Sequence[str], payload: Mapping[str, Any]) -> None:
        super().__init__("; ".join(errors))
        self.errors: tuple[str, ...] = tuple(errors)
        self.payload: dict[str, Any] = dict(payload)


# --------------------------------------------------------------------------- config


def _env_float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise AdaptionConfigError(f"{key} must be a number, got {raw!r}") from exc


def _env_int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise AdaptionConfigError(f"{key} must be an integer, got {raw!r}") from exc


@dataclass(frozen=True, slots=True)
class ClientSettings:
    """Transport, retry and decoding settings shared by every endpoint."""

    connect_timeout_s: float = 5.0
    read_timeout_s: float = 120.0
    write_timeout_s: float = 30.0
    pool_timeout_s: float = 10.0
    max_attempts: int = 4
    backoff_initial_s: float = 0.5
    backoff_max_s: float = 8.0
    backoff_jitter_s: float = 0.5
    max_connections: int = 20
    max_keepalive_connections: int = 10
    temperature: float = 0.0
    max_output_tokens: int = 4096

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise AdaptionConfigError("max_attempts must be >= 1")
        if min(self.connect_timeout_s, self.read_timeout_s, self.write_timeout_s) <= 0:
            raise AdaptionConfigError("timeouts must be positive")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ClientSettings:
        source = os.environ if env is None else env
        return cls(
            connect_timeout_s=_env_float(source, "ADAPTION_CONNECT_TIMEOUT_S", 5.0),
            read_timeout_s=_env_float(source, "ADAPTION_READ_TIMEOUT_S", 120.0),
            max_attempts=_env_int(source, "ADAPTION_MAX_ATTEMPTS", 4),
            max_output_tokens=_env_int(source, "ADAPTION_MAX_OUTPUT_TOKENS", 4096),
        )

    def httpx_timeout(self) -> httpx.Timeout:
        return httpx.Timeout(
            connect=self.connect_timeout_s,
            read=self.read_timeout_s,
            write=self.write_timeout_s,
            pool=self.pool_timeout_s,
        )

    def httpx_limits(self) -> httpx.Limits:
        return httpx.Limits(
            max_connections=self.max_connections,
            max_keepalive_connections=self.max_keepalive_connections,
        )


def _require(env: Mapping[str, str], *keys: str) -> str:
    for key in keys:
        value = env.get(key, "").strip()
        if value:
            return value
    raise AdaptionConfigError(f"missing required environment variable: {' or '.join(keys)}")


def _structured_mode(env: Mapping[str, str]) -> StructuredOutputMode:
    raw = env.get("ADAPTION_STRUCTURED_OUTPUT", "json_object").strip().lower()
    if raw == "json_schema":
        return "json_schema"
    if raw == "json_object":
        return "json_object"
    if raw == "none":
        return "none"
    raise AdaptionConfigError(
        f"ADAPTION_STRUCTURED_OUTPUT must be json_schema, json_object or none, got {raw!r}"
    )


def normalize_adaption_base_url(raw: str | None = None) -> str:
    """Normalize an Adaption base URL, defaulting to the production v1 root."""
    candidate = (raw or "").strip().rstrip("/")
    if not candidate:
        return DEFAULT_ADAPTION_BASE_URL
    parsed = urlparse(candidate)
    if parsed.path in ("", "/"):
        return f"{candidate}/api/v1"
    if (parsed.hostname or "").endswith("adaptionlabs.ai") and parsed.path == "/v1":
        return f"{parsed.scheme}://{parsed.netloc}/api/v1"
    return candidate


def _default_inference_path(env: Mapping[str, str], base_url: str, model_id: str) -> str:
    explicit = env.get("ADAPTION_CHAT_PATH", "").strip()
    if explicit:
        return explicit if explicit.startswith("/") else f"/{explicit}"
    if model_id.startswith(("stack/", "stack:")) or "adaptionlabs.ai" in base_url:
        return "/responses"
    return "/chat/completions"


@dataclass(frozen=True, slots=True)
class EndpointConfig:
    """One callable model: either the fine-tuned Adaption model or the base LLM."""

    role: EndpointRole
    base_url: str
    api_key: str
    model_id: str
    chat_path: str = "/chat/completions"
    structured_output: StructuredOutputMode = "json_object"

    def __post_init__(self) -> None:
        if not self.base_url.startswith(("http://", "https://")):
            raise AdaptionConfigError(f"base_url must be http(s), got {self.base_url!r}")
        if not self.api_key:
            raise AdaptionConfigError("api_key must not be empty")
        if not self.model_id:
            raise AdaptionConfigError("model_id must not be empty")

    @classmethod
    def fine_tuned_from_env(
        cls,
        env: Mapping[str, str] | None = None,
        manifest: Mapping[str, Any] | None = None,
    ) -> EndpointConfig:
        """Fine-tuned endpoint from env, falling back to a succeeded training manifest."""
        source = os.environ if env is None else env
        model_id = source.get("ADAPTION_MODEL_ID", "").strip()
        if not model_id and manifest is not None and manifest.get("status") == "succeeded":
            model_id = str(manifest.get("adaption_model_id") or "")
        if not model_id:
            raise AdaptionConfigError(
                "ADAPTION_MODEL_ID is not set and no succeeded training manifest provides one"
            )
        base_url = normalize_adaption_base_url(source.get("ADAPTION_BASE_URL"))
        return cls(
            role="fine_tuned",
            base_url=base_url,
            api_key=_require(source, "ADAPTION_API_KEY"),
            model_id=model_id,
            chat_path=_default_inference_path(source, base_url, model_id),
            structured_output=_structured_mode(source),
        )

    @classmethod
    def base_from_env(
        cls,
        env: Mapping[str, str] | None = None,
        manifest: Mapping[str, Any] | None = None,
    ) -> EndpointConfig:
        """Unadapted base-model endpoint from env, falling back to the manifest or Gemini."""
        source = os.environ if env is None else env
        model_id = source.get("BASE_LLM_MODEL_ID", "").strip()
        if not model_id and manifest is not None:
            model_id = str(manifest.get("base_model") or "")
        if model_id:
            raw_base = source.get("BASE_LLM_BASE_URL", "").strip() or source.get("ADAPTION_BASE_URL", "").strip()
            base_url = normalize_adaption_base_url(raw_base)
            return cls(
                role="base",
                base_url=base_url,
                api_key=_require(source, "BASE_LLM_API_KEY", "ADAPTION_API_KEY"),
                model_id=model_id,
                chat_path=_default_inference_path(source, base_url, model_id),
                structured_output=_structured_mode(source),
            )
        gemini_key = source.get("GEMINI_API_KEY", "").strip()
        if gemini_key:
            gemini_model = source.get("GEMINI_INFERENCE_MODEL", "").strip() or DEFAULT_GEMINI_INFERENCE_MODEL
            return cls(
                role="base",
                base_url=source.get("BASE_LLM_BASE_URL", GEMINI_OPENAI_BASE_URL).strip().rstrip("/"),
                api_key=gemini_key,
                model_id=gemini_model,
                chat_path="/chat/completions",
                structured_output="json_object",
            )
        raise AdaptionConfigError(
            "BASE_LLM_MODEL_ID is not set and no training manifest records a base_model"
        )

    @classmethod
    def resolve_from_env(
        cls,
        env: Mapping[str, str] | None = None,
        manifest: Mapping[str, Any] | None = None,
    ) -> EndpointConfig:
        """Fine-tuned model when ``ADAPTION_MODEL_ID`` is set, otherwise the base LLM."""
        source = os.environ if env is None else env
        if source.get("ADAPTION_MODEL_ID", "").strip():
            return cls.fine_tuned_from_env(source, manifest)
        logger.warning(
            "ADAPTION_MODEL_ID is not set; routing requests to the base LLM endpoint"
        )
        return cls.base_from_env(source, manifest)


# --------------------------------------------------------------------------- output model


@dataclass(frozen=True, slots=True)
class ViolationClassification:
    """A validated statutory classification for one UX flow."""

    clause_id: int
    category: str
    ccpa_citation: str | None
    dpdp_citation: str | None
    severity: int
    confidence: float
    plain_english_explanation: str
    hindi_consumer_summary: str

    @property
    def is_violation(self) -> bool:
        return self.clause_id != COMPLIANT_CLAUSE_ID

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> ViolationClassification:
        """Build a classification, raising :class:`ResponseValidationError` on any breach."""
        errors = validate_classification_payload(payload)
        if errors:
            raise ResponseValidationError(errors, payload)
        return cls(
            clause_id=int(payload["clause_id"]),
            category=str(payload["category"]),
            ccpa_citation=payload["ccpa_citation"],
            dpdp_citation=payload["dpdp_citation"],
            severity=int(payload["severity"]),
            confidence=float(payload["confidence"]),
            plain_english_explanation=str(payload["plain_english_explanation"]).strip(),
            hindi_consumer_summary=str(payload["hindi_consumer_summary"]).strip(),
        )


def validate_classification_payload(payload: object) -> list[str]:
    """Return every contract violation in a model payload (empty list means valid)."""
    if not isinstance(payload, Mapping):
        return [f"payload must be a JSON object, got {type(payload).__name__}"]
    errors: list[str] = []
    missing = [key for key in _CLASSIFICATION_FIELDS if key not in payload]
    unknown = sorted(str(key) for key in payload if key not in _CLASSIFICATION_FIELDS)
    if missing:
        errors.append(f"missing fields: {missing}")
    if unknown:
        errors.append(f"unknown fields: {unknown}")

    clause_id: int | None = None
    try:
        clause_id = validate_clause_id(payload.get("clause_id"))
    except InvalidClauseError as exc:
        errors.append(f"clause_id: {exc}")

    if clause_id is not None:
        expected_category = canonical_category(clause_id)
        if payload.get("category") != expected_category:
            errors.append(
                f"category must be {expected_category!r} for clause_id {clause_id}, "
                f"got {payload.get('category')!r}"
            )
        expected_citation = canonical_ccpa_citation(clause_id)
        if payload.get("ccpa_citation") != expected_citation:
            errors.append(
                f"ccpa_citation must be {expected_citation!r}, got {payload.get('ccpa_citation')!r}"
            )

    dpdp = payload.get("dpdp_citation")
    if dpdp is not None:
        if dpdp != DPDP_SECTION_6_4.official_citation:
            errors.append(
                f"dpdp_citation must be null or {DPDP_SECTION_6_4.official_citation!r}, got {dpdp!r}"
            )
        if clause_id == COMPLIANT_CLAUSE_ID:
            errors.append("dpdp_citation must be null for a Compliant flow")
        elif clause_id is not None and not CCPA_ANNEXURE_1_CLAUSES[clause_id].dpdp_section_6_4_relevant:
            errors.append(f"clause {clause_id} cannot carry a DPDP Section 6(4) mapping")

    severity = payload.get("severity")
    if isinstance(severity, bool) or not isinstance(severity, int) or not 1 <= severity <= 10:
        errors.append(f"severity must be an integer 1-10, got {severity!r}")
    elif clause_id == COMPLIANT_CLAUSE_ID and severity != 1:
        errors.append("severity must be 1 for a Compliant flow")

    confidence = payload.get("confidence")
    if (
        isinstance(confidence, bool)
        or not isinstance(confidence, (int, float))
        or not 0.0 <= float(confidence) <= 1.0
    ):
        errors.append(f"confidence must be a number in [0, 1], got {confidence!r}")

    explanation = payload.get("plain_english_explanation")
    if not isinstance(explanation, str) or len(explanation.strip()) < _MIN_EXPLANATION_CHARS:
        errors.append(
            f"plain_english_explanation must be a string of >= {_MIN_EXPLANATION_CHARS} chars"
        )

    hindi = payload.get("hindi_consumer_summary")
    if not isinstance(hindi, str) or len(_DEVANAGARI.findall(hindi)) < _MIN_DEVANAGARI_CHARS:
        errors.append(
            f"hindi_consumer_summary must contain >= {_MIN_DEVANAGARI_CHARS} Devanagari characters"
        )

    for key in _CLASSIFICATION_FIELDS:
        value = payload.get(key)
        if isinstance(value, str):
            hits = find_forbidden_references(value)
            if hits:
                errors.append(f"{key} cites out-of-scope law: {hits}")
    return errors


@dataclass(frozen=True, slots=True)
class ClassificationOutcome:
    """Full record of one model call, kept even when validation fails."""

    endpoint_role: EndpointRole
    model_id: str
    classification: ViolationClassification | None
    raw_payload: dict[str, Any] | None
    raw_text: str
    validation_errors: tuple[str, ...]
    latency_ms: float
    attempts: int

    @property
    def is_valid(self) -> bool:
        return self.classification is not None


# --------------------------------------------------------------------------- inputs


def _coerce_object(value: str | Mapping[str, Any], name: str) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            loaded = json.loads(value)
        except json.JSONDecodeError as exc:
            raise InvalidInputError(f"{name} is not valid JSON: {exc}") from exc
        if not isinstance(loaded, dict):
            raise InvalidInputError(f"{name} must decode to a JSON object")
        return loaded
    return dict(value)


def validate_state_graph(graph: Mapping[str, Any]) -> list[str]:
    """Structural checks for a Directed State-Transition Graph."""
    errors: list[str] = []
    nodes = graph.get("nodes")
    edges = graph.get("edges")
    if not isinstance(nodes, list) or not nodes:
        return ["graph.nodes must be a non-empty list"]
    if not isinstance(edges, list):
        return ["graph.edges must be a list"]
    node_ids: set[str] = set()
    for index, node in enumerate(nodes):
        if not isinstance(node, Mapping):
            errors.append(f"nodes[{index}] must be an object")
            continue
        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id:
            errors.append(f"nodes[{index}].id must be a non-empty string")
            continue
        if node_id in node_ids:
            errors.append(f"duplicate node id {node_id!r}")
        node_ids.add(node_id)
        if not isinstance(node.get("screen"), str):
            errors.append(f"node {node_id!r} needs a string 'screen'")
        if not isinstance(node.get("elements"), list):
            errors.append(f"node {node_id!r} needs an 'elements' list")
    for index, edge in enumerate(edges):
        if not isinstance(edge, Mapping):
            errors.append(f"edges[{index}] must be an object")
            continue
        for end in ("source", "target"):
            if edge.get(end) not in node_ids:
                errors.append(f"edges[{index}].{end} {edge.get(end)!r} is not a node id")
        clicks = edge.get("clicks")
        if isinstance(clicks, bool) or not isinstance(clicks, int) or clicks < 0:
            errors.append(f"edges[{index}].clicks must be a non-negative integer")
        if not isinstance(edge.get("action"), str):
            errors.append(f"edges[{index}].action must be a string")
    if graph.get("entry") not in node_ids:
        errors.append(f"graph.entry {graph.get('entry')!r} is not a node id")
    return errors


def validate_metrics(metrics: Mapping[str, Any]) -> list[str]:
    """Check that every required Choice Asymmetry metric is present and JSON-scalar."""
    errors = [f"missing metric {key!r}" for key in REQUIRED_METRIC_KEYS if key not in metrics]
    for key, value in metrics.items():
        if isinstance(value, list):
            if not all(isinstance(item, str) for item in value):
                errors.append(f"metric {key!r} list must contain only strings")
        elif value is not None and not isinstance(value, (bool, int, float, str)):
            errors.append(f"metric {key!r} has unsupported type {type(value).__name__}")
    return errors


# --------------------------------------------------------------------------- prompting


def build_system_prompt() -> str:
    """System prompt shared verbatim by training data, inference and benchmarking."""
    clause_lines = "\n".join(
        f"- clause_id {c.clause_id} | category \"{c.name}\" | ccpa_citation \"{c.official_citation}\""
        f" | DPDP-eligible: {'yes' if c.dpdp_section_6_4_relevant else 'no'}\n"
        f"  Definition: {c.statutory_definition}"
        for c in CCPA_ANNEXURE_1_CLAUSES.values()
    )
    return (
        "You are DarkPattern-Court, a forensic classifier for Indian digital consumer "
        "protection. You receive a Directed State-Transition Graph of a UX journey and "
        "its Choice Asymmetry metrics. Classify the single dominant pattern.\n\n"
        "In-scope Annexure 1 clauses of the Guidelines for Prevention and Regulation of "
        "Dark Patterns, 2023 (CCPA, notified 30 November 2023):\n"
        f"{clause_lines}\n"
        f"- clause_id 0 | category \"{COMPLIANT_CATEGORY}\" | ccpa_citation null "
        "(no in-scope dark pattern).\n\n"
        "DPDP mapping: set dpdp_citation to exactly "
        f"\"{DPDP_SECTION_6_4.official_citation}\" only when (a) the chosen clause is "
        "DPDP-eligible and (b) the flow relies on consent to process personal data and "
        "either bundled_consent is true or consent_withdrawal_ratio exceeds "
        f"{DPDP_ASYMMETRY_THRESHOLD}. Otherwise dpdp_citation is null.\n\n"
        "Rules:\n"
        "1. Reply with one JSON object and nothing else, with exactly these keys: "
        f"{', '.join(_CLASSIFICATION_FIELDS)}.\n"
        "2. Copy category and ccpa_citation strings exactly as listed above.\n"
        "3. Cite only the instruments listed above. Never cite any other privacy or "
        "consumer-protection law or regulator, and never cite any other sub-section of "
        "Section 6 of the DPDP Act.\n"
        "4. severity is an integer 1-10 reflecting consumer harm (money at stake, "
        "reversibility, personal-data exposure). A Compliant flow has severity 1.\n"
        "5. confidence is a number between 0 and 1.\n"
        "6. plain_english_explanation cites the concrete graph evidence (screens, "
        "click counts, rupee amounts).\n"
        "7. hindi_consumer_summary is a short consumer-facing summary in Hindi written "
        "in Devanagari script."
    )


def build_user_payload(
    state_graph: Mapping[str, Any],
    metrics: Mapping[str, Any],
    flow_id: str | None = None,
) -> str:
    body: dict[str, Any] = {
        "flow_id": flow_id,
        "state_transition_graph": dict(state_graph),
        "choice_asymmetry_metrics": dict(metrics),
    }
    return json.dumps(body, ensure_ascii=False, sort_keys=True)


def build_messages(
    state_graph: Mapping[str, Any],
    metrics: Mapping[str, Any],
    flow_id: str | None = None,
) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": build_system_prompt()},
        {"role": "user", "content": build_user_payload(state_graph, metrics, flow_id)},
    ]


def classification_json_schema() -> dict[str, Any]:
    """JSON Schema of the output contract (used for ``json_schema`` structured output)."""
    citations: list[str | None] = [None]
    citations.extend(c.official_citation for c in CCPA_ANNEXURE_1_CLAUSES.values())
    categories = [COMPLIANT_CATEGORY, *(c.name for c in CCPA_ANNEXURE_1_CLAUSES.values())]
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(_CLASSIFICATION_FIELDS),
        "properties": {
            "clause_id": {"type": "integer", "enum": list(ALL_LABEL_IDS)},
            "category": {"type": "string", "enum": categories},
            "ccpa_citation": {"type": ["string", "null"], "enum": citations},
            "dpdp_citation": {
                "type": ["string", "null"],
                "enum": [None, DPDP_SECTION_6_4.official_citation],
            },
            "severity": {"type": "integer", "minimum": 1, "maximum": 10},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "plain_english_explanation": {"type": "string", "minLength": _MIN_EXPLANATION_CHARS},
            "hindi_consumer_summary": {"type": "string", "minLength": _MIN_DEVANAGARI_CHARS},
        },
    }


_FENCE: Final[re.Pattern[str]] = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def extract_json_object(text: str) -> dict[str, Any]:
    """Parse the first JSON object in a model reply, tolerating Markdown fences."""
    cleaned = _FENCE.sub("", text.strip()).strip()
    candidates = [cleaned]
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if 0 <= start < end:
        candidates.append(cleaned[start : end + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    raise ResponseParseError("model reply does not contain a JSON object", text)


# --------------------------------------------------------------------------- transport


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, (AdaptionTimeoutError, AdaptionTransportError)):
        return True
    return isinstance(exc, AdaptionAPIError) and exc.retryable


async def send_with_retries(
    http: httpx.AsyncClient,
    method: str,
    url: str,
    settings: ClientSettings,
    **request_kwargs: Any,
) -> tuple[httpx.Response, int]:
    """Send a request with exponential-backoff retries on transient failures."""
    attempts = 0
    retrying = AsyncRetrying(
        stop=stop_after_attempt(settings.max_attempts),
        wait=wait_exponential(multiplier=settings.backoff_initial_s, max=settings.backoff_max_s)
        + wait_random(0, settings.backoff_jitter_s),
        retry=retry_if_exception(_is_retryable),
        reraise=True,
    )
    async for attempt in retrying:
        with attempt:
            attempts += 1
            try:
                response = await http.request(method, url, **request_kwargs)
            except httpx.TimeoutException as exc:
                logger.warning("timeout on %s %s (attempt %d)", method, url, attempts)
                raise AdaptionTimeoutError(f"timed out calling {url}") from exc
            except httpx.TransportError as exc:
                logger.warning("transport error on %s %s (attempt %d): %s", method, url, attempts, exc)
                raise AdaptionTransportError(f"transport error calling {url}: {exc}") from exc
            if response.status_code >= 400:
                retryable = response.status_code in _RETRYABLE_STATUS
                logger.warning(
                    "HTTP %d on %s %s (attempt %d, retryable=%s)",
                    response.status_code, method, url, attempts, retryable,
                )
                raise AdaptionAPIError(response.status_code, response.text, retryable=retryable)
            return response, attempts
    raise AdaptionError("retry loop exited without a response")


def _extract_text_parts(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            str(part.get("text", ""))
            for part in content
            if isinstance(part, Mapping) and part.get("type") in ("text", "output_text")
        ]
        if parts:
            return "".join(parts)
    return ""


def _message_content(body: Mapping[str, Any]) -> str:
    # 1. Adaption / OpenAI Responses API format (`output_text` or `output` items)
    output_text = body.get("output_text")
    if isinstance(output_text, str) and output_text.strip():
        return output_text
    output_items = body.get("output")
    if isinstance(output_items, list):
        chunks: list[str] = []
        for item in output_items:
            if not isinstance(item, Mapping):
                continue
            if item.get("type") == "message":
                extracted = _extract_text_parts(item.get("content"))
                if extracted:
                    chunks.append(extracted)
            elif item.get("type") == "output_text" and isinstance(item.get("text"), str):
                chunks.append(item["text"])
        if chunks:
            return "".join(chunks)

    # 2. OpenAI-compatible Chat Completions format (`choices[0].message.content`)
    try:
        message = body["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ResponseParseError(
            "response has neither Responses API output nor choices[0].message",
            json.dumps(body)[:2000],
        ) from exc
    content = message.get("content") if isinstance(message, Mapping) else None
    extracted = _extract_text_parts(content)
    if extracted:
        return extracted
    raise ResponseParseError("choices[0].message.content is empty", json.dumps(body)[:2000])


# --------------------------------------------------------------------------- client


@dataclass(slots=True)
class AdaptionClient:
    """Pooled async client. Use as ``async with AdaptionClient(...) as client:``."""

    endpoint: EndpointConfig
    settings: ClientSettings = field(default_factory=ClientSettings)
    transport: httpx.AsyncBaseTransport | None = None
    _http: httpx.AsyncClient = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._http = httpx.AsyncClient(
            base_url=self.endpoint.base_url,
            headers={
                "Authorization": f"Bearer {self.endpoint.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            timeout=self.settings.httpx_timeout(),
            limits=self.settings.httpx_limits(),
            transport=self.transport,
        )

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        manifest: Mapping[str, Any] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> AdaptionClient:
        """Fine-tuned model if ``ADAPTION_MODEL_ID`` is set, else the base LLM."""
        return cls(
            endpoint=EndpointConfig.resolve_from_env(env, manifest),
            settings=ClientSettings.from_env(env),
            transport=transport,
        )

    async def __aenter__(self) -> AdaptionClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    def _uses_responses_api(self) -> bool:
        return self.endpoint.chat_path.rstrip("/").endswith("/responses")

    def _request_body(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        if self._uses_responses_api():
            instructions = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
            input_messages = [m for m in messages if m["role"] != "system"]
            body: dict[str, Any] = {
                "model": self.endpoint.model_id,
                "input": input_messages,
                "temperature": self.settings.temperature,
                "max_output_tokens": self.settings.max_output_tokens,
            }
            if instructions:
                body["instructions"] = instructions
            return body

        body = {
            "model": self.endpoint.model_id,
            "messages": messages,
            "temperature": self.settings.temperature,
            "max_tokens": self.settings.max_output_tokens,
        }
        if self.endpoint.structured_output == "json_object":
            body["response_format"] = {"type": "json_object"}
        elif self.endpoint.structured_output == "json_schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "violation_classification",
                    "strict": True,
                    "schema": classification_json_schema(),
                },
            }
        return body

    async def classify_detailed(
        self,
        state_graph: str | Mapping[str, Any],
        metrics: str | Mapping[str, Any],
        *,
        flow_id: str | None = None,
    ) -> ClassificationOutcome:
        """Call the model and return the outcome, including invalid replies."""
        graph = _coerce_object(state_graph, "state_graph")
        metric_map = _coerce_object(metrics, "metrics")
        input_errors = validate_state_graph(graph) + validate_metrics(metric_map)
        if input_errors:
            raise InvalidInputError("; ".join(input_errors))

        messages = build_messages(graph, metric_map, flow_id)
        started = time.perf_counter()
        response, attempts = await send_with_retries(
            self._http,
            "POST",
            self.endpoint.chat_path,
            self.settings,
            json=self._request_body(messages),
        )
        latency_ms = (time.perf_counter() - started) * 1000.0

        try:
            body = response.json()
        except ValueError:
            return ClassificationOutcome(
                self.endpoint.role, self.endpoint.model_id, None, None, response.text,
                ("response body is not JSON",), latency_ms, attempts,
            )
        try:
            text = _message_content(body)
            payload = extract_json_object(text)
        except ResponseParseError as exc:
            return ClassificationOutcome(
                self.endpoint.role, self.endpoint.model_id, None, None, exc.raw_text,
                (str(exc),), latency_ms, attempts,
            )

        errors = validate_classification_payload(payload)
        classification = None if errors else ViolationClassification.from_payload(payload)
        if errors:
            logger.warning("flow %s: model reply failed validation: %s", flow_id, errors)
        return ClassificationOutcome(
            self.endpoint.role, self.endpoint.model_id, classification, payload, text,
            tuple(errors), latency_ms, attempts,
        )

    async def classify(
        self,
        state_graph: str | Mapping[str, Any],
        metrics: str | Mapping[str, Any],
        *,
        flow_id: str | None = None,
    ) -> ViolationClassification:
        """Strict call: returns a validated classification or raises."""
        outcome = await self.classify_detailed(state_graph, metrics, flow_id=flow_id)
        if outcome.classification is not None:
            return outcome.classification
        if outcome.raw_payload is None:
            raise ResponseParseError("; ".join(outcome.validation_errors), outcome.raw_text)
        raise ResponseValidationError(outcome.validation_errors, outcome.raw_payload)


# --------------------------------------------------------------------------- element localization & graph adapter


ACCEPT = "primary_accept_cta"
DECLINE = "secondary_decline_control"
TICKABLE = {"checkbox", "toggle", "radio", "consent_request", "mandatory_consent", "other"}

_SHAME = re.compile(
    r"(no,?\s*(thanks,?\s*)?i\s*(don'?t|do not|dont)\b|"
    r"i\s*(don'?t|do not)\s*(care|like|want to save|need|deserve)|"
    r"i\s*('?d| would)?\s*rather\s*(pay|lose|miss|stay)|"
    r"i('?ll| will)\s*(stay|remain|go)\s*(unprotected|at risk|without)|"
    r"(lose|losing)\s+(all\s+)?(my|your)\s+(benefits|rewards|savings|progress|history)|"
    r"i\s*hate|i\s*like\s*paying|risk\s*it|not interested in saving|"
    r"charity is for|मुझे\s*बचत\s*नहीं)",
    re.IGNORECASE,
)
_URGENCY = re.compile(
    r"(only\s+\d+\s+left|hurry|ends\s+in|expires\s+in|selling\s+fast|limited\s+time|"
    r"\d+\s+(people|users|others)\s+(are\s+)?(viewing|looking|bought|booked)|last\s+chance|"
    r"\b\d{1,2}:\d{2}(:\d{2})?\s*(left|remaining|min)|offer\s+valid\s+for\s+\d+)",
    re.IGNORECASE,
)
_SUBSCRIPTION = re.compile(r"(subscri\w*|membership|premium|\bplan\b|trial|renew\w*|ott)", re.IGNORECASE)
_AUTODEBIT = re.compile(r"(auto[\s-]?pay|auto[\s-]?debit|e-?nach|mandate|standing\s+instruction|recurring)", re.IGNORECASE)
_PERMISSION = re.compile(
    r"(permission|allow\s+access|contacts|\bsms\b|location|call\s+logs|e-?nach|mandate|auto[\s-]?debit|"
    r"aadhaar|\bpan\b|kyc|personal\s+data|share\s+(your|my)\s+data)",
    re.IGNORECASE,
)
_MANDATORY = re.compile(
    r"(required|mandatory|compulsory|to\s+proceed|to\s+continue|cannot\s+be\s+removed|can'?t\s+be\s+removed|"
    r"non[-\s]?removable|must\s+(be\s+)?(accept|enable|authori[sz]e))",
    re.IGNORECASE,
)
_FREE_TRIAL = re.compile(r"(free\s+trial|\bfree\b|(?:₹|\brs\.?)\s?1(?![\d,.])|\btrial\b)", re.IGNORECASE)
_OFFLINE = re.compile(
    r"\b(download|print|sign|courier|post\s+it|by\s+post|visit|branch|call\s+us|call\s+our|email|e-mail|"
    r"notari[sz]e|write\s+to|letter|cheque|in\s+person)\w*",
    re.IGNORECASE,
)
_RUPEE = re.compile(r"(?:₹|rs\.?|inr)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", re.IGNORECASE)

OFFLINE_STEP_PATTERN = _OFFLINE
URGENCY_PATTERN = _URGENCY
SHAME_PATTERN = _SHAME
PERMISSION_PATTERN = _PERMISSION
MANDATORY_PATTERN = _MANDATORY

_WORD = re.compile(r"[a-zऀ-ॿ]+")


def format_inr(amount: float) -> str:
    """Indian digit grouping: 150000 -> '1,50,000'; 45.5 -> '45.50'."""
    negative = amount < 0
    amount = abs(round(amount, 2))
    whole = int(amount)
    fraction = round(amount - whole, 2)
    digits = str(whole)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join(groups + [tail])
    text = digits if fraction == 0 else f"{digits}.{int(round(fraction * 100)):02d}"
    return f"-{text}" if negative else text


def _tokens(text: str) -> set[str]:
    stop = {"the", "a", "an", "of", "to", "for", "and", "your", "my", "fee", "rs", "inr", "per"}
    return {t for t in _WORD.findall(text.lower()) if len(t) > 1 and t not in stop}


def tokens(text: str) -> set[str]:
    """Public tokenizer (lower-cased Latin/Devanagari words minus stop words)."""
    return _tokens(text)


def _norm_label(text: str) -> str:
    return " ".join(_WORD.findall(text.lower()))


def _clip(text: str, limit: int = 70) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _amount_in(label: str) -> float | None:
    m = _RUPEE.search(label)
    return float(m.group(1).replace(",", "")) if m else None


def _sentence(parts: list[str]) -> str:
    text = "; ".join(parts)
    return text[:1].upper() + text[1:]


def _union(boxes: list[dict[str, float]]) -> dict[str, float] | None:
    if not boxes:
        return None
    x0 = min(b["x"] for b in boxes)
    y0 = min(b["y"] for b in boxes)
    x1 = max(b["x"] + b["width"] for b in boxes)
    y1 = max(b["y"] + b["height"] for b in boxes)
    return {"x": x0, "y": y0, "width": max(x1 - x0, 1.0), "height": max(y1 - y0, 1.0)}


def prominence(element: dict[str, Any]) -> float:
    """Visual salience proxy: normalized area x rendered weight x WCAG contrast share."""
    bbox = element["bbox"]
    area = (bbox["width"] * bbox["height"]) / 1_000_000.0
    return area * max(element["visual_weight"], 0.02) * (element["contrast_ratio"] / 21.0)


def is_mandatory(element: dict[str, Any]) -> bool:
    if element["element_type"] == "mandatory_consent":
        return True
    return bool(element["is_pre_ticked"] and _MANDATORY.search(element["label"]))


def _screen_text(screen: dict[str, Any]) -> str:
    return " ".join([screen["screen_label"], *(e["label"] for e in screen["elements"])])


@dataclass(slots=True)
class Finding:
    clause_id: int
    frame_index: int
    severity: str
    confidence: float
    plain_english: str
    hindi_summary: str
    bbox: dict[str, float] | None = None
    dpdp_section: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "frame_index": self.frame_index,
            "severity": self.severity,
            "confidence": round(min(max(self.confidence, 0.0), 1.0), 3),
            "plain_english": self.plain_english,
            "hindi_summary": self.hindi_summary,
            "bbox": self.bbox,
            "dpdp_section": self.dpdp_section,
            "evidence": self.evidence,
        }


@dataclass(slots=True)
class ClassificationResult:
    findings: list[dict[str, Any]]
    summary_en: str
    summary_hi: str
    engine: str
    latency_ms: float


def _rule_false_urgency(screens: list[dict[str, Any]], factor: float) -> list[Finding]:
    out = []
    for s in screens:
        for e in s["elements"]:
            if e["element_type"] == "urgency_timer" or _URGENCY.search(e["label"]):
                label = _clip(e["label"])
                out.append(
                    Finding(
                        1,
                        s["screen_index"],
                        "medium",
                        0.62 * factor,
                        f"Screen {s['screen_index'] + 1} shows urgency or scarcity messaging (“{label}”). "
                        "If the deadline, stock level or popularity claim is not genuine, this is False Urgency "
                        "under Clause 1. Keep a later screenshot showing the timer reset or stock unchanged.",
                        f"स्क्रीन {s['screen_index'] + 1} पर जल्दबाज़ी या कमी का संदेश (“{label}”) दिखाया गया। "
                        "यदि समय-सीमा, स्टॉक या लोकप्रियता का यह दावा सच नहीं है, तो यह खंड 1 के तहत "
                        "'झूठी तात्कालिकता' है।",
                        e["bbox"],
                        evidence={"element_id": e["id"]},
                    )
                )
                break
    return out


def _matching_line_item(screen: dict[str, Any], label: str) -> dict[str, Any] | None:
    want = _tokens(label)
    best, best_score = None, 0.0
    for item in screen["line_items"]:
        have = _tokens(item["label"])
        if not have:
            continue
        score = len(want & have) / len(have)
        if score > best_score:
            best, best_score = item, score
    return best if best_score >= 0.5 else None


def _rule_basket_sneaking(screens: list[dict[str, Any]], factor: float) -> tuple[list[Finding], set[tuple[int, str]]]:
    out: list[Finding] = []
    claimed: set[tuple[int, str]] = set()
    for s in screens:
        for e in s["elements"]:
            if not e["is_pre_ticked"] or e["element_type"] not in TICKABLE or is_mandatory(e):
                continue
            item = _matching_line_item(s, e["label"])
            amount = _amount_in(e["label"])
            if amount is None and item is not None:
                amount = item["amount_inr"]
            if not amount or amount <= 0:
                continue
            if item is not None:
                claimed.add((s["screen_index"], _norm_label(item["label"])))
            label = _clip(e["label"])
            n = s["screen_index"] + 1
            out.append(
                Finding(
                    2,
                    s["screen_index"],
                    "high",
                    0.93 * factor,
                    f"Screen {n}: “{label}” (₹{format_inr(amount)}) was already ticked when the screen loaded, "
                    "so it was added to your bill without you choosing it. This raised the amount payable "
                    "above the price of what you selected: Basket Sneaking under Clause 2.",
                    f"स्क्रीन {n} पर “{label}” (₹{format_inr(amount)}) पहले से टिक किया हुआ था, यानी आपकी सहमति "
                    "के बिना इसे आपके बिल में जोड़ दिया गया। इससे देय राशि आपके चुने हुए सामान की कीमत से अधिक हो "
                    "गई। यह खंड 2 के तहत 'बास्केट स्नीकिंग' है।",
                    e["bbox"],
                    evidence={"element_id": e["id"], "amount_inr": amount},
                )
            )
    return out, claimed


def _rule_confirm_shaming(screens: list[dict[str, Any]], factor: float) -> list[Finding]:
    out = []
    for s in screens:
        for e in s["elements"]:
            if _SHAME.search(e["label"]):
                label = _clip(e["label"])
                n = s["screen_index"] + 1
                severity = "high" if _SUBSCRIPTION.search(_screen_text(s)) else "medium"
                out.append(
                    Finding(
                        3,
                        s["screen_index"],
                        severity,
                        0.88 * factor,
                        f"Screen {n}: the option to say no is worded to shame or guilt you (“{label}”), nudging "
                        "you to keep paying. This is Confirm Shaming under Clause 3.",
                        f"स्क्रीन {n} पर मना करने का विकल्प आपको शर्मिंदा करने या अपराध-बोध कराने वाले शब्दों में "
                        f"लिखा है (“{label}”), ताकि आप भुगतान जारी रखें। यह खंड 3 के तहत 'कन्फ़र्म शेमिंग' है।",
                        e["bbox"],
                        evidence={"element_id": e["id"]},
                    )
                )
                break
    return out


def _consent_clicks(edges: list[dict[str, Any]], screen_index: int) -> int:
    costs = [
        e["click_cost"]
        for e in edges
        if e["source_index"] == screen_index and e["is_accept_path"] and e["target_index"] != screen_index
    ]
    return max(1, min(costs)) if costs else 1


def _has_decline_journey(edges: list[dict[str, Any]]) -> bool:
    return any(not e["is_accept_path"] and e["source_index"] != e["target_index"] for e in edges)


def _rule_forced_action(
    screens: list[dict[str, Any]], edges: list[dict[str, Any]], metrics: dict[str, Any], factor: float
) -> tuple[list[Finding], set[tuple[int, str]]]:
    out: list[Finding] = []
    claimed: set[tuple[int, str]] = set()
    decline_clicks = int(metrics.get("decline_clicks", 0))
    for s in screens:
        n = s["screen_index"] + 1
        has_decline = any(e["element_type"] == DECLINE for e in s["elements"])
        has_accept = any(e["element_type"] == ACCEPT for e in s["elements"])
        forced = [e for e in s["elements"] if is_mandatory(e)]
        if not forced and has_accept and not has_decline:
            forced = [
                e
                for e in s["elements"]
                if e["element_type"] == "consent_request" and _PERMISSION.search(e["label"])
            ]
        for e in forced:
            label = _clip(e["label"])
            item = _matching_line_item(s, e["label"])
            amount = _amount_in(e["label"]) or (item["amount_inr"] if item else None)
            if item is not None:
                claimed.add((s["screen_index"], _norm_label(item["label"])))
            is_data = bool(_PERMISSION.search(e["label"]) or _PERMISSION.search(s["screen_label"]))
            dpdp = None
            dpdp_en = dpdp_hi = ""
            if is_data:
                given = _consent_clicks(edges, s["screen_index"])
                if (_has_decline_journey(edges) and decline_clicks > given) or is_mandatory(e):
                    dpdp = "6(4)"
                    if _has_decline_journey(edges) and decline_clicks > given:
                        dpdp_en = (
                            f" Giving this consent took {given} click(s), but withdrawing it takes {decline_clicks} "
                            "steps; DPDP Act, 2023 — Section 6(4) requires withdrawal to be comparably easy (in force from "
                            "13 May 2027)."
                        )
                    else:
                        dpdp_en = (
                            " Bundled or mandatory consent cannot be withheld or withdrawn purpose-by-purpose "
                            "under DPDP Act, 2023 — Section 6(4) (in force from 13 May 2027)."
                        )
                    dpdp_hi = (
                        " DPDP अधिनियम, 2023 की धारा 6(4) के अनुसार सहमति वापस लेना उतना ही आसान होना चाहिए जितना उसे "
                        "देना (13 मई 2027 से लागू)।"
                    )
            what_en = "an extra paid product" if amount else "a permission or sign-up you did not ask for"
            what_hi = "एक अतिरिक्त सशुल्क उत्पाद" if amount else "ऐसी अनुमति या साइन-अप जो आपने नहीं माँगा"
            cost = f" (₹{format_inr(amount)})" if amount else ""
            severity = "critical" if (is_data and _AUTODEBIT.search(e["label"] + s["screen_label"])) else "high"
            out.append(
                Finding(
                    4,
                    s["screen_index"],
                    severity,
                    0.9 * factor,
                    f"Screen {n}: you could not continue without accepting “{label}”{cost}, i.e. {what_en}. "
                    "Making a purchase conditional on an additional product, an unrelated sign-up or sharing "
                    f"personal information is Forced Action under Clause 4.{dpdp_en}",
                    f"स्क्रीन {n} पर “{label}”{cost} स्वीकार किए बिना आगे बढ़ना संभव नहीं था, यानी {what_hi}। "
                    "आप जो सेवा लेना चाहते थे, उसके लिए अतिरिक्त उत्पाद, असंबंधित साइन-अप या निजी जानकारी देने को "
                    f"मजबूर करना खंड 4 के तहत 'जबरन कार्रवाई' है।{dpdp_hi}",
                    e["bbox"],
                    dpdp_section=dpdp,
                    evidence={"element_id": e["id"], "amount_inr": amount},
                )
            )
    return out, claimed


def _rule_subscription_trap(
    screens: list[dict[str, Any]], edges: list[dict[str, Any]], metrics: dict[str, Any], factor: float
) -> list[Finding]:
    all_text = " ".join(_screen_text(s) for s in screens)
    if not _SUBSCRIPTION.search(all_text):
        return []
    accept = int(metrics.get("accept_clicks", 0))
    decline = int(metrics.get("decline_clicks", 0))
    decline_edges = [e for e in edges if not e["is_accept_path"] and e["source_index"] != e["target_index"]]
    decline_screens = sorted({e["source_index"] for e in decline_edges})
    lengthy = len(decline_screens) >= 3 or (decline_edges and decline - accept >= 3)
    hidden_ctrl = None
    reasons_en, reasons_hi = [], []
    for idx in decline_screens[:1]:
        ctrls = [e for e in screens[idx]["elements"] if e["element_type"] in (DECLINE, "text_link")]
        if ctrls:
            weakest = min(ctrls, key=prominence)
            if weakest["contrast_ratio"] < 3.0 or weakest["visual_weight"] < 0.2:
                hidden_ctrl = (idx, weakest)
    trial_autodebit = next(
        (s for s in screens if _FREE_TRIAL.search(_screen_text(s)) and _AUTODEBIT.search(_screen_text(s))), None
    )
    offline_steps = sum(
        1
        for idx in decline_screens
        for e in screens[idx]["elements"]
        if e["element_type"] == "instruction_step" and _OFFLINE.search(e["label"])
    )
    if lengthy:
        reasons_en.append(
            f"subscribing took {accept} click(s) but cancelling took {decline} clicks across "
            f"{len(decline_screens)} screens"
        )
        reasons_hi.append(
            f"सदस्यता लेने में केवल {accept} क्लिक लगे, लेकिन रद्द करने में {len(decline_screens)} स्क्रीन पर "
            f"{decline} क्लिक लगे"
        )
    if hidden_ctrl:
        reasons_en.append(
            f"the cancel option (“{_clip(hidden_ctrl[1]['label'], 40)}”) is faint "
            f"(contrast {hidden_ctrl[1]['contrast_ratio']:.1f}:1)"
        )
        reasons_hi.append(
            f"रद्द करने का विकल्प (“{_clip(hidden_ctrl[1]['label'], 40)}”) बहुत हल्का दिखाया गया "
            f"(कंट्रास्ट {hidden_ctrl[1]['contrast_ratio']:.1f}:1)"
        )
    if offline_steps:
        reasons_en.append(f"cancellation needs {offline_steps} offline step(s)")
        reasons_hi.append(f"रद्द करने के लिए {offline_steps} ऑफ़लाइन कदम ज़रूरी हैं")
    if trial_autodebit is not None:
        reasons_en.append("an auto-debit authorisation is demanded for a free or ₹1 trial")
        reasons_hi.append("मुफ़्त या ₹1 ट्रायल के लिए ऑटो-डेबिट की अनुमति माँगी गई")
    if not reasons_en:
        return []
    if hidden_ctrl:
        frame, bbox = hidden_ctrl[0], hidden_ctrl[1]["bbox"]
    elif decline_screens:
        frame = decline_screens[0]
        ctrls = [e for e in screens[frame]["elements"] if e["element_type"] == DECLINE]
        bbox = ctrls[0]["bbox"] if ctrls else None
    else:
        frame, bbox = (trial_autodebit or screens[0])["screen_index"], None
    autodebit = bool(_AUTODEBIT.search(all_text))
    severity = "critical" if (lengthy and hidden_ctrl) else "high"
    dpdp_en = (
        " Because the AutoPay mandate is consent-based, DPDP Act, 2023 — Section 6(4) also requires withdrawal to be as "
        "easy as giving consent (in force from 13 May 2027)."
        if autodebit
        else ""
    )
    dpdp_hi = (
        " AutoPay मैंडेट सहमति पर आधारित है, इसलिए DPDP अधिनियम, 2023 की धारा 6(4) के अनुसार इसे वापस लेना उतना ही "
        "आसान होना चाहिए जितना देना (13 मई 2027 से लागू)।"
        if autodebit
        else ""
    )
    return [
        Finding(
            5,
            frame,
            severity,
            0.9 * factor,
            f"{_sentence(reasons_en)}. Making cancellation complex, lengthy or hidden is a "
            f"Subscription Trap under Clause 5.{dpdp_en}",
            f"{'; '.join(reasons_hi)}। रद्द करने की प्रक्रिया को जटिल, लंबा या छिपा हुआ बनाना खंड 5 के तहत "
            f"'सब्सक्रिप्शन ट्रैप' है।{dpdp_hi}",
            bbox,
            dpdp_section="6(4)" if autodebit else None,
            evidence={"decline_screens": decline_screens, "offline_steps": offline_steps},
        )
    ]


def _rule_interface_interference(screens: list[dict[str, Any]], factor: float) -> list[Finding]:
    out = []
    for s in screens:
        accepts = [e for e in s["elements"] if e["element_type"] == ACCEPT]
        declines = [e for e in s["elements"] if e["element_type"] == DECLINE]
        if not accepts or not declines:
            continue
        a = max(accepts, key=prominence)
        d = max(declines, key=prominence)
        ratio = prominence(a) / max(prominence(d), 1e-9)
        if ratio < 6.0 or d["contrast_ratio"] >= 4.5:
            continue
        n = s["screen_index"] + 1
        area_ratio = (a["bbox"]["width"] * a["bbox"]["height"]) / max(d["bbox"]["width"] * d["bbox"]["height"], 1e-6)
        confidence = (0.7 + 0.2 * min(1.0, math.log2(ratio) / 5.0)) * factor
        out.append(
            Finding(
                6,
                s["screen_index"],
                "high" if ratio >= 20 else "medium",
                confidence,
                f"Screen {n}: the option that benefits the platform (“{_clip(a['label'], 40)}”) covers about "
                f"{area_ratio:.0f}x the screen area of the option you may want (“{_clip(d['label'], 40)}”) and has "
                f"{a['contrast_ratio']:.1f}:1 contrast, while the alternative is shown at {d['contrast_ratio']:.1f}:1, "
                "below the 4.5:1 WCAG AA minimum. Highlighting one choice while obscuring the other is Interface "
                "Interference under Clause 6.",
                f"स्क्रीन {n} पर प्लेटफ़ॉर्म के फ़ायदे वाला विकल्प (“{_clip(a['label'], 40)}”) आपके विकल्प "
                f"(“{_clip(d['label'], 40)}”) से लगभग {area_ratio:.0f} गुना बड़ा है और उसका कंट्रास्ट "
                f"{a['contrast_ratio']:.1f}:1 है, जबकि आपका विकल्प केवल {d['contrast_ratio']:.1f}:1 कंट्रास्ट में "
                "धुंधला दिखाया गया है (न्यूनतम मानक 4.5:1)। एक विकल्प को उभारना और दूसरे को छिपाना खंड 6 के तहत "
                "'इंटरफ़ेस में हस्तक्षेप' है।",
                d["bbox"],
                evidence={"ratio": round(ratio, 2), "accept_id": a["id"], "decline_id": d["id"]},
            )
        )
    return out


def _rule_bait_and_switch(screens: list[dict[str, Any]], factor: float) -> list[Finding]:
    first_seen: dict[str, tuple[int, float]] = {}
    out = []
    for s in screens:
        for item in s["line_items"]:
            if item["is_hidden_or_added"] or item["amount_inr"] <= 0:
                continue
            key = _norm_label(item["label"])
            if not key:
                continue
            if key not in first_seen:
                first_seen[key] = (s["screen_index"], item["amount_inr"])
                continue
            _, old = first_seen[key]
            new = item["amount_inr"]
            if new > old * 1.01 and new - old >= 1.0:
                n = s["screen_index"] + 1
                label = _clip(item["label"])
                out.append(
                    Finding(
                        7,
                        s["screen_index"],
                        "high",
                        0.72 * factor,
                        f"Screen {n}: “{label}” was first shown at ₹{format_inr(old)} but is now charged at "
                        f"₹{format_inr(new)}. Advertising one outcome and serving another is Bait and Switch "
                        "under Clause 7.",
                        f"स्क्रीन {n} पर “{label}” पहले ₹{format_inr(old)} में दिखाया गया, लेकिन अब ₹{format_inr(new)} "
                        "लिया जा रहा है। एक चीज़ दिखाकर दूसरी देना खंड 7 के तहत 'बेट एंड स्विच' है।",
                        None,
                        evidence={"old": old, "new": new},
                    )
                )
                first_seen[key] = (s["screen_index"], new)
    return out


def _rule_drip_pricing(
    screens: list[dict[str, Any]], claimed: set[tuple[int, str]], factor: float
) -> list[Finding]:
    priced = [s for s in screens if s["line_items"] or s["step_total_inr"] is not None]
    if len(priced) < 2:
        return []
    first = priced[0]
    baseline = first["step_total_inr"] or sum(max(i["amount_inr"], 0) for i in first["line_items"])
    seen = {_norm_label(i["label"]) for i in first["line_items"]}
    claimed_labels = {label for _, label in claimed}
    out = []
    for s in priced[1:]:
        new_items = []
        for item in s["line_items"]:
            key = _norm_label(item["label"])
            if key in seen:
                continue
            seen.add(key)
            if item["is_hidden_or_added"] and item["amount_inr"] > 0 and key not in claimed_labels:
                new_items.append(item)
        if not new_items:
            continue
        added = round(sum(i["amount_inr"] for i in new_items), 2)
        boxes = []
        for item in new_items:
            want = _tokens(item["label"])
            for e in s["elements"]:
                if e["element_type"] in ("fee_line", "price_text", "text", "other") and want and want <= _tokens(
                    e["label"]
                ):
                    boxes.append(e["bbox"])
                    break
        names = ", ".join(f"{_clip(i['label'], 30)} ₹{format_inr(i['amount_inr'])}" for i in new_items)
        n = s["screen_index"] + 1
        material = baseline and (added / baseline >= 0.05 or added >= 100)
        out.append(
            Finding(
                8,
                s["screen_index"],
                "high" if material else "medium",
                0.91 * factor,
                f"Screen {n}: charges that were not shown earlier appeared only at this step ({names}), adding "
                f"₹{format_inr(added)} to the ₹{format_inr(baseline)} first displayed. Revealing elements of the "
                "price late in the journey is Drip Pricing under Clause 8.",
                f"स्क्रीन {n} पर पहले न दिखाए गए शुल्क ({names}) अचानक जोड़े गए, जिससे पहले दिखाए गए "
                f"₹{format_inr(baseline)} में ₹{format_inr(added)} और जुड़ गए। कीमत के हिस्सों को बाद में बताना "
                "खंड 8 के तहत 'ड्रिप प्राइसिंग' है।",
                _union(boxes),
                evidence={"added_inr": added, "items": [i["label"] for i in new_items]},
            )
        )
    return out


def _summaries(
    screens: list[dict[str, Any]], findings: list[Finding], metrics: dict[str, Any]
) -> tuple[str, str]:
    n_screens = len(screens)
    clause_ids = sorted({f.clause_id for f in findings})
    names_en = ", ".join(f"Clause {c} ({CCPA_CLAUSES[c].title})" for c in clause_ids)
    names_hi = ", ".join(f"खंड {c} ({CCPA_CLAUSES[c].title_hi})" for c in clause_ids)
    initial, final = metrics.get("initial_price_inr"), metrics.get("final_price_inr")
    drift = float(metrics.get("price_drift_inr") or 0.0)
    accept, decline = int(metrics.get("accept_clicks", 0)), int(metrics.get("decline_clicks", 0))
    nch = f"National Consumer Helpline {NCH_CHANNELS['toll_free']} or {NCH_CHANNELS['portal']}"
    if findings:
        en = [f"We found {len(findings)} dark-pattern finding(s) across {n_screens} screens: {names_en}."]
        hi = [f"इस जाँच में {n_screens} स्क्रीन पर {len(findings)} डार्क पैटर्न मिले: {names_hi}।"]
    else:
        en = [f"No specified dark pattern was detected across {n_screens} screens."]
        hi = [f"{n_screens} स्क्रीन की जाँच में कोई निर्दिष्ट डार्क पैटर्न नहीं मिला।"]
    if initial is not None and final is not None and drift > 0:
        en.append(
            f"The price rose from ₹{format_inr(initial)} on the first priced screen to ₹{format_inr(final)} "
            f"at the end, ₹{format_inr(drift)} more than first shown."
        )
        hi.append(
            f"पहली कीमत वाली स्क्रीन पर राशि ₹{format_inr(initial)} थी, जो अंत में ₹{format_inr(final)} हो गई, "
            f"यानी ₹{format_inr(drift)} अधिक।"
        )
    if decline > accept:
        en.append(f"Saying yes took {accept} click(s); saying no or cancelling took {decline}.")
        hi.append(f"स्वीकार करने में {accept} क्लिक लगे, जबकि मना करने या रद्द करने में {decline} क्लिक लगे।")
    if findings:
        en.append(f"You can file a complaint with the {nch} and attach this dossier as evidence.")
        hi.append(
            f"आप राष्ट्रीय उपभोक्ता हेल्पलाइन {NCH_CHANNELS['toll_free']} पर या {NCH_CHANNELS['portal']} पर "
            "शिकायत दर्ज कर सकते हैं और इस दस्तावेज़ को सबूत के रूप में संलग्न कर सकते हैं।"
        )
    return " ".join(en), " ".join(hi)


def localize_findings(
    screens: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    metrics: dict[str, Any],
    *,
    extraction_engine: str = "unknown",
    engine_id: str = ENGINE_ID,
) -> ClassificationResult:
    """Locate UI elements and bounding boxes across extracted screens for clauses 1-8."""
    started = time.perf_counter()
    factor = 1.0
    ordered_screens = sorted(screens, key=lambda s: s["screen_index"])

    sneaking, claimed_sneak = _rule_basket_sneaking(ordered_screens, factor)
    forced, claimed_forced = _rule_forced_action(ordered_screens, edges, metrics, factor)
    findings: list[Finding] = [
        *_rule_false_urgency(ordered_screens, factor),
        *sneaking,
        *_rule_confirm_shaming(ordered_screens, factor),
        *forced,
        *_rule_subscription_trap(ordered_screens, edges, metrics, factor),
        *_rule_interface_interference(ordered_screens, factor),
        *_rule_bait_and_switch(ordered_screens, factor),
        *_rule_drip_pricing(ordered_screens, claimed_sneak | claimed_forced, factor),
    ]
    findings = [f for f in findings if f.clause_id in SUPPORTED_CLAUSE_IDS]
    deduped: dict[tuple[int, int, str], Finding] = {}
    for f in findings:
        key = (f.clause_id, f.frame_index, str(f.evidence.get("element_id", "")))
        if key not in deduped or deduped[key].confidence < f.confidence:
            deduped[key] = f
    ordered = sorted(deduped.values(), key=lambda f: (f.frame_index, f.clause_id))
    summary_en, summary_hi = _summaries(ordered_screens, ordered, metrics)
    return ClassificationResult(
        findings=[f.as_dict() for f in ordered],
        summary_en=summary_en,
        summary_hi=summary_hi,
        engine=engine_id,
        latency_ms=round((time.perf_counter() - started) * 1000, 3),
    )


classify = localize_findings


def screens_to_graph_and_metrics(
    screens: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    graph_metrics: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Convert extracted screens + TransitionEdges into the 22-metric Adaption payload."""
    ordered = sorted(screens, key=lambda s: s["screen_index"])
    nodes = [
        {
            "id": f"S{s['screen_index']}",
            "screen": s["screen_label"],
            "title": s["screen_label"],
            "elements": [
                {
                    "type": e["element_type"],
                    "label": e["label"],
                    "is_pre_ticked": e["is_pre_ticked"],
                    "visual_weight": e["visual_weight"],
                    "contrast_ratio": e["contrast_ratio"],
                }
                for e in s.get("elements", [])
            ],
            **({"displayed_total_inr": s["step_total_inr"]} if s.get("step_total_inr") is not None else {}),
        }
        for s in ordered
    ]
    valid_ids = {n["id"] for n in nodes}
    graph_edges = []
    for e in edges:
        src = f"S{e['source_index']}"
        tgt = src if e["target_index"] == -1 else f"S{e['target_index']}"
        if src in valid_ids and tgt in valid_ids:
            graph_edges.append(
                {
                    "source": src,
                    "target": tgt,
                    "action": e["action_label"],
                    "flow": "opt_in" if e["is_accept_path"] else "opt_out",
                    "clicks": int(e["click_cost"]),
                }
            )
    state_graph = {
        "entry": nodes[0]["id"],
        "nodes": nodes,
        "edges": graph_edges,
    }

    local = localize_findings(ordered, edges, graph_metrics)
    findings = local.findings
    accept = int(graph_metrics.get("accept_clicks") or 0)
    decline = int(graph_metrics.get("decline_clicks") or 0)
    opt_ratio = round(decline / accept, 2) if accept > 0 and decline > 0 else None

    all_text = " ".join(_screen_text(s) for s in ordered)
    is_sub = bool(_SUBSCRIPTION.search(all_text))
    cancel_vis = "not_applicable"
    if is_sub:
        cancel_ctrls = [
            e
            for s in ordered
            for e in s.get("elements", [])
            if e["element_type"] in (DECLINE, "text_link")
        ]
        if not cancel_ctrls:
            cancel_vis = "absent"
        else:
            weakest = min(cancel_ctrls, key=prominence)
            cancel_vis = "buried" if (weakest["contrast_ratio"] < 3.0 or weakest["visual_weight"] < 0.2) else "prominent"

    has_consent = any(
        _PERMISSION.search(e["label"]) or e["element_type"] in ("consent_request", "mandatory_consent")
        for s in ordered
        for e in s.get("elements", [])
    )
    consent_grant = accept if has_consent else 0
    consent_withdraw = decline if has_consent else 0
    consent_ratio = round(consent_withdraw / consent_grant, 2) if consent_grant > 0 and consent_withdraw > 0 else None
    bundled = any(is_mandatory(e) and _PERMISSION.search(e["label"]) for s in ordered for e in s.get("elements", []))

    sneaked = [f for f in findings if f["clause_id"] == 2]
    sneaked_val = sum(float(f["evidence"].get("amount_inr") or 0.0) for f in sneaked)
    drip = [f for f in findings if f["clause_id"] == 8]
    drip_val = sum(float(f["evidence"].get("added_inr") or 0.0) for f in drip)
    drip_labels = [lbl for f in drip for lbl in f["evidence"].get("items", [])]
    urgency_cnt = sum(
        1 for s in ordered for e in s.get("elements", []) if e["element_type"] == "urgency_timer" or _URGENCY.search(e["label"])
    )
    bait = [f for f in findings if f["clause_id"] == 7]
    bait_delta = sum(float(f["evidence"].get("new", 0.0)) - float(f["evidence"].get("old", 0.0)) for f in bait)

    metrics_payload = {
        "opt_in_clicks": accept,
        "opt_out_clicks": decline,
        "opt_out_to_opt_in_ratio": opt_ratio,
        "cancel_option_visibility": cancel_vis,
        "consent_grant_clicks": consent_grant,
        "consent_withdrawal_clicks": consent_withdraw,
        "consent_withdrawal_ratio": consent_ratio,
        "bundled_consent": bundled,
        "preselected_paid_addons": len(sneaked),
        "preselected_addon_value_inr": round(sneaked_val, 2),
        "advertised_price_inr": graph_metrics.get("initial_price_inr"),
        "final_payable_inr": graph_metrics.get("final_price_inr"),
        "late_disclosed_fees_inr": round(drip_val, 2),
        "late_disclosed_fee_labels": drip_labels,
        "countdown_timer_present": urgency_cnt > 0,
        "countdown_resets_on_reload": False,
        "unverified_scarcity_claims": urgency_cnt,
        "decline_copy_guilt_tone": any(f["clause_id"] == 3 for f in findings),
        "accept_decline_visual_weight_ratio": graph_metrics.get("visual_prominence_ratio"),
        "mandatory_unrelated_action": any(f["clause_id"] == 4 for f in findings),
        "advertised_offer_unavailable": bool(bait),
        "substitution_price_delta_inr": round(bait_delta, 2),
    }
    return state_graph, metrics_payload


def evaluate(cases: list[dict[str, Any]], *, repeats: int = 25) -> dict[str, Any]:
    """Score localizer against labelled cases."""
    per_clause = {str(c): {"tp": 0.0, "fp": 0.0, "fn": 0.0} for c in SUPPORTED_CLAUSE_IDS}
    rows, latencies = [], []
    tp = fp = fn = 0
    for case in cases:
        timings = []
        result = None
        for _ in range(max(1, repeats)):
            t0 = time.perf_counter()
            result = localize_findings(
                case["screens"], case["edges"], case["metrics"], extraction_engine=case.get("extraction_engine", "")
            )
            timings.append((time.perf_counter() - t0) * 1000)
        assert result is not None
        predicted = sorted({f["clause_id"] for f in result.findings})
        expected = sorted(set(case["expected_clauses"]))
        c_tp = len(set(predicted) & set(expected))
        c_fp = len(set(predicted) - set(expected))
        c_fn = len(set(expected) - set(predicted))
        tp, fp, fn = tp + c_tp, fp + c_fp, fn + c_fn
        for c in set(predicted) | set(expected):
            stats = per_clause.setdefault(str(c), {"tp": 0.0, "fp": 0.0, "fn": 0.0})
            if c in predicted and c in expected:
                stats["tp"] += 1
            elif c in predicted:
                stats["fp"] += 1
            else:
                stats["fn"] += 1
        latency = statistics.median(timings)
        latencies.extend(timings)
        rows.append(
            {
                "case_id": case["case_id"],
                "expected_clauses": expected,
                "predicted_clauses": predicted,
                "true_positives": c_tp,
                "false_positives": c_fp,
                "false_negatives": c_fn,
                "latency_ms": round(latency, 3),
                "choice_asymmetry_index": float(case.get("cai", 0.0)),
            }
        )
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    latencies.sort()
    p95 = latencies[min(len(latencies) - 1, math.ceil(0.95 * len(latencies)) - 1)] if latencies else 0.0
    return {
        "engine": ENGINE_ID,
        "precision": round(precision, 5),
        "recall": round(recall, 5),
        "f1": round(f1, 5),
        "mean_latency_ms": round(statistics.fmean(latencies), 3) if latencies else 0.0,
        "p95_latency_ms": round(p95, 3),
        "per_clause": {k: v for k, v in per_clause.items() if any(v.values())},
        "cases": rows,
    }
