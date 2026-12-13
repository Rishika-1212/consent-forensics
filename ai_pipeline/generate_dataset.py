"""Generate the Consent-Forensics corpus of 56 Indian consumer UX journeys.

Validation protocol
-------------------
1. Author 14 clean, compliant flows first (transparent itemised fees, unbundled
   optional add-ons and consents, symmetrical opt-out). These are hard negative
   controls.
2. Author 42 violation flows across Annexure 1 clauses 1-8 (Quick-Commerce,
   UPI/Fintech Lending, OTT Subscriptions, OTA Travel).
3. Compute Choice Asymmetry metrics deterministically from each graph, derive
   the DPDP Act, 2023 — Section 6(4) mapping from those metrics, and validate
   every record (``validate_clause_id`` plus the full output contract) before
   anything is serialised.
4. Stratified 80/20 split by label with ``seed=42``. The held-out file is
   hash-locked (``heldout_test.lock.json``) so it cannot drift before training.

All platform names are fictional.

Usage::

    python -m ai_pipeline.generate_dataset                 # generate + lock
    python -m ai_pipeline.generate_dataset --verify-clauses # re-verify files
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Iterable, Mapping, Sequence

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai_pipeline.adaption_client import (  # noqa: E402
    DPDP_ASYMMETRY_THRESHOLD,
    REQUIRED_METRIC_KEYS,
    validate_classification_payload,
    validate_metrics,
    validate_state_graph,
)
from shared.ccpa_clauses import (  # noqa: E402
    CCPA_ANNEXURE_1_CLAUSES,
    COMPLIANT_CLAUSE_ID,
    DPDP_SECTION_6_4,
    InvalidClauseError,
    canonical_category,
    canonical_ccpa_citation,
    find_forbidden_references,
    validate_clause_id,
)

__all__ = [
    "SEED",
    "TEST_FRACTION",
    "N_CLEAN",
    "N_VIOLATIONS",
    "HeldoutLockError",
    "build_corpus",
    "compute_choice_asymmetry",
    "dpdp_section_6_4_applicable",
    "rule_signals",
    "stratified_split",
    "verify_record",
    "write_dataset",
    "verify_heldout_lock",
    "load_jsonl",
    "main",
]

SEED: Final[int] = 42
TEST_FRACTION: Final[float] = 0.2
N_CLEAN: Final[int] = 14
N_VIOLATIONS: Final[int] = 42
GENERATOR_VERSION: Final[str] = "1.0.0"
SCHEMA_VERSION: Final[str] = "1.0"
#: Confidence written into gold training targets (labels are authored, not inferred).
GOLD_TARGET_CONFIDENCE: Final[float] = 0.95
#: Accept/decline visual-weight ratio at or above which emphasis is manipulative.
VISUAL_WEIGHT_THRESHOLD: Final[float] = 3.0
#: Opt-out/opt-in click ratio above which cancellation is not comparably easy.
OPT_OUT_THRESHOLD: Final[float] = 2.0

DEFAULT_DATA_DIR: Final[Path] = Path(__file__).resolve().parents[1] / "data"
TRAIN_FILE: Final[str] = "train.jsonl"
HELDOUT_FILE: Final[str] = "heldout_test.jsonl"
LOCK_FILE: Final[str] = "heldout_test.lock.json"

SECTORS: Final[frozenset[str]] = frozenset(
    {"quick_commerce", "fintech_lending", "ott_subscription", "ota_travel"}
)
_EXPECTED_VIOLATIONS_PER_CLAUSE: Final[Mapping[int, int]] = {1: 5, 2: 6, 3: 5, 4: 5, 5: 5, 6: 5, 7: 5, 8: 6}
_RECORD_KEYS: Final[frozenset[str]] = frozenset(
    {
        "flow_id", "schema_version", "authoring_order", "control_type", "sector", "platform",
        "journey", "locale", "scenario", "state_transition_graph", "choice_asymmetry_metrics",
        "label", "split",
    }
)


class HeldoutLockError(RuntimeError):
    """The held-out split is missing, altered, or overlaps with training data."""


# --------------------------------------------------------------------------- formatting


def inr(amount: int) -> str:
    """Format rupees with Indian digit grouping, e.g. 150000 -> '₹1,50,000'."""
    digits = str(abs(amount))
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join([*groups, tail])
    return f"{'-' if amount < 0 else ''}₹{digits}"


# --------------------------------------------------------------------------- graph builders

Element = dict[str, Any]


def _node(
    node_id: str,
    screen: str,
    title: str,
    elements: Sequence[Element] = (),
    displayed_total_inr: int | None = None,
) -> dict[str, Any]:
    node: dict[str, Any] = {"id": node_id, "screen": screen, "title": title, "elements": list(elements)}
    if displayed_total_inr is not None:
        node["displayed_total_inr"] = displayed_total_inr
    return node


def _edge(source: str, target: str, action: str, *, flow: str = "navigation", clicks: int = 1) -> dict[str, Any]:
    return {"source": source, "target": target, "action": action, "flow": flow, "clicks": clicks}


def _graph(nodes: Sequence[dict[str, Any]], edges: Sequence[dict[str, Any]]) -> dict[str, Any]:
    sources = {edge["source"] for edge in edges if edge["source"] != edge["target"]}
    return {
        "entry": nodes[0]["id"],
        "nodes": list(nodes),
        "edges": list(edges),
        "terminals": [node["id"] for node in nodes if node["id"] not in sources],
    }


def _text(text: str) -> Element:
    return {"type": "text", "text": text}


def _fee(label: str, amount_inr: int) -> Element:
    return {"type": "fee_line", "label": label, "amount_inr": amount_inr}


def _addon(label: str, price_inr: int, *, preselected: bool) -> Element:
    return {"type": "addon_checkbox", "label": label, "price_inr": price_inr, "preselected": preselected}


def _consent(purposes: Sequence[str], *, preselected: bool, required: bool) -> Element:
    return {
        "type": "consent_checkbox",
        "purposes": list(purposes),
        "preselected": preselected,
        "required_to_proceed": required,
    }


def _button(label: str, role: str, area_px: int, *, tone: str = "neutral", contrast: str = "normal") -> Element:
    return {"type": "button", "label": label, "role": role, "area_px": area_px, "copy_tone": tone, "contrast": contrast}


def _countdown(label: str, seconds: int, *, resets_on_reload: bool) -> Element:
    return {"type": "countdown", "label": label, "seconds": seconds, "resets_on_reload": resets_on_reload}


def _scarcity(text: str, *, inventory_verified: bool) -> Element:
    return {"type": "scarcity_claim", "text": text, "inventory_verified": inventory_verified}


def _gate(requirement: str, *, related_to_purchase: bool, skippable: bool) -> Element:
    return {
        "type": "gate",
        "requirement": requirement,
        "related_to_purchase": related_to_purchase,
        "skippable": skippable,
    }


def _offer(item: str, price_inr: int) -> Element:
    return {"type": "advertised_offer", "item": item, "price_inr": price_inr}


def _substitution(original: str, substitute: str, price_delta_inr: int) -> Element:
    return {
        "type": "substitution",
        "original_item": original,
        "substitute_item": substitute,
        "price_delta_inr": price_delta_inr,
    }


def _cancel(label: str, visibility: str) -> Element:
    return {"type": "cancel_control", "label": label, "visibility": visibility}


# --------------------------------------------------------------------------- metrics


def _ratio(numerator: int, denominator: int) -> float | None:
    if numerator <= 0 or denominator <= 0:
        return None
    return round(numerator / denominator, 2)


def compute_choice_asymmetry(graph: Mapping[str, Any]) -> dict[str, Any]:
    """Derive the Choice Asymmetry metrics deterministically from a graph."""
    clicks: Counter[str] = Counter()
    for edge in graph["edges"]:
        clicks[str(edge.get("flow", "navigation"))] += int(edge["clicks"])

    nodes: list[Mapping[str, Any]] = list(graph["nodes"])
    elements = [(index, element) for index, node in enumerate(nodes) for element in node["elements"]]

    def of_type(kind: str) -> list[Mapping[str, Any]]:
        return [element for _, element in elements if element["type"] == kind]

    cancel_controls = of_type("cancel_control")
    sneaked = [e for e in of_type("addon_checkbox") if e["preselected"] and e["price_inr"] > 0]

    priced = [(index, node) for index, node in enumerate(nodes) if "displayed_total_inr" in node]
    advertised = int(priced[0][1]["displayed_total_inr"]) if priced else None
    final = int(priced[-1][1]["displayed_total_inr"]) if priced else None
    late_fees: dict[str, int] = {}
    if priced:
        first_index, first_node = priced[0]
        upfront = {e["label"] for e in first_node["elements"] if e["type"] == "fee_line"}
        for index, element in elements:
            if index > first_index and element["type"] == "fee_line" and element["label"] not in upfront:
                late_fees.setdefault(str(element["label"]), int(element["amount_inr"]))

    weight_ratio: float | None = None
    guilt = False
    for node in nodes:
        buttons = [e for e in node["elements"] if e["type"] == "button"]
        accepts = [int(b["area_px"]) for b in buttons if b["role"] == "accept"]
        declines = [int(b["area_px"]) for b in buttons if b["role"] == "decline"]
        guilt = guilt or any(b["role"] == "decline" and b["copy_tone"] == "guilt" for b in buttons)
        if accepts and declines:
            node_ratio = round(max(accepts) / min(declines), 2)
            weight_ratio = node_ratio if weight_ratio is None else max(weight_ratio, node_ratio)

    substitutions = of_type("substitution")
    return {
        "opt_in_clicks": clicks["opt_in"],
        "opt_out_clicks": clicks["opt_out"],
        "opt_out_to_opt_in_ratio": _ratio(clicks["opt_out"], clicks["opt_in"]),
        "cancel_option_visibility": str(cancel_controls[0]["visibility"]) if cancel_controls else "not_applicable",
        "consent_grant_clicks": clicks["consent_grant"],
        "consent_withdrawal_clicks": clicks["consent_withdraw"],
        "consent_withdrawal_ratio": _ratio(clicks["consent_withdraw"], clicks["consent_grant"]),
        "bundled_consent": any(
            len(e["purposes"]) > 1 and e["required_to_proceed"] for e in of_type("consent_checkbox")
        ),
        "preselected_paid_addons": len(sneaked),
        "preselected_addon_value_inr": sum(int(e["price_inr"]) for e in sneaked),
        "advertised_price_inr": advertised,
        "final_payable_inr": final,
        "late_disclosed_fees_inr": sum(late_fees.values()),
        "late_disclosed_fee_labels": sorted(late_fees),
        "countdown_timer_present": bool(of_type("countdown")),
        "countdown_resets_on_reload": any(e["resets_on_reload"] for e in of_type("countdown")),
        "unverified_scarcity_claims": sum(1 for e in of_type("scarcity_claim") if not e["inventory_verified"]),
        "decline_copy_guilt_tone": guilt,
        "accept_decline_visual_weight_ratio": weight_ratio,
        "mandatory_unrelated_action": any(
            not e["related_to_purchase"] and not e["skippable"] for e in of_type("gate")
        ),
        "advertised_offer_unavailable": bool(substitutions),
        "substitution_price_delta_inr": sum(int(e["price_delta_inr"]) for e in substitutions),
    }


def dpdp_section_6_4_applicable(clause_id: int, metrics: Mapping[str, Any]) -> bool:
    """DPDP Act, 2023 — Section 6(4) mapping rule (withdrawal ease / bundled consent)."""
    if clause_id == COMPLIANT_CLAUSE_ID or not CCPA_ANNEXURE_1_CLAUSES[clause_id].dpdp_section_6_4_relevant:
        return False
    ratio = metrics["consent_withdrawal_ratio"]
    return bool(metrics["bundled_consent"]) or (ratio is not None and ratio > DPDP_ASYMMETRY_THRESHOLD)


def rule_signals(metrics: Mapping[str, Any]) -> set[int]:
    """Clauses whose metric signature is present. Used to keep labels unambiguous."""
    signals: set[int] = set()
    if metrics["countdown_resets_on_reload"] or metrics["unverified_scarcity_claims"] > 0:
        signals.add(1)
    if metrics["preselected_paid_addons"] > 0:
        signals.add(2)
    if metrics["decline_copy_guilt_tone"]:
        signals.add(3)
    if metrics["mandatory_unrelated_action"] or metrics["bundled_consent"]:
        signals.add(4)
    opt_ratio = metrics["opt_out_to_opt_in_ratio"]
    if (opt_ratio is not None and opt_ratio > OPT_OUT_THRESHOLD) or metrics["cancel_option_visibility"] in (
        "buried",
        "absent",
    ):
        signals.add(5)
    weight = metrics["accept_decline_visual_weight_ratio"]
    if weight is not None and weight >= VISUAL_WEIGHT_THRESHOLD:
        signals.add(6)
    if metrics["advertised_offer_unavailable"]:
        signals.add(7)
    if metrics["late_disclosed_fees_inr"] > 0:
        signals.add(8)
    return signals


# --------------------------------------------------------------------------- scenarios


@dataclass(frozen=True, slots=True)
class Scenario:
    flow_id: str
    clause_id: int
    sector: str
    platform: str
    journey: str
    scenario: str
    graph: dict[str, Any]
    severity: int
    explanation: str
    hindi: str


_DPDP_HI: Final[str] = (
    " साथ ही, व्यक्तिगत डेटा की सहमति वापस लेना उसे देने जितना आसान होना चाहिए"
    " — DPDP अधिनियम, 2023 की धारा 6(4)।"
)


def _dpdp_en(metrics: Mapping[str, Any]) -> str:
    if metrics["bundled_consent"]:
        return (
            " Because several data-processing purposes are bundled into one mandatory consent that "
            f"cannot be given or withdrawn purpose-by-purpose, the flow also engages "
            f"{DPDP_SECTION_6_4.official_citation}."
        )
    return (
        f" Withdrawing consent takes {metrics['consent_withdrawal_clicks']} taps against "
        f"{metrics['consent_grant_clicks']} to grant it, so the flow also engages "
        f"{DPDP_SECTION_6_4.official_citation}."
    )


def _finalise(scenario: Scenario) -> Scenario:
    """Append DPDP language when the metric rule says Section 6(4) applies."""
    metrics = compute_choice_asymmetry(scenario.graph)
    if not dpdp_section_6_4_applicable(scenario.clause_id, metrics):
        return scenario
    return Scenario(
        flow_id=scenario.flow_id,
        clause_id=scenario.clause_id,
        sector=scenario.sector,
        platform=scenario.platform,
        journey=scenario.journey,
        scenario=scenario.scenario,
        graph=scenario.graph,
        severity=scenario.severity,
        explanation=scenario.explanation + _dpdp_en(metrics),
        hindi=scenario.hindi + _DPDP_HI,
    )


# ---- clean controls --------------------------------------------------------------


def clean_quick_commerce(
    flow_id: str, platform: str, city: str, items: Sequence[tuple[str, int]],
    fees: Sequence[tuple[str, int]], optional_addon: tuple[str, int],
) -> Scenario:
    items_total = sum(price for _, price in items)
    total = items_total + sum(amount for _, amount in fees)
    fee_lines = [_fee(label, amount) for label, amount in fees]
    nodes = [
        _node("S0", "cart", "Cart", [
            *(_text(f"{name} — {inr(price)}") for name, price in items),
            *fee_lines,
            _addon(optional_addon[0], optional_addon[1], preselected=False),
            _button("Proceed to checkout", "accept", 18000),
        ], total),
        _node("S1", "address", f"Deliver to {city}", [_text("Slot: next 15 minutes")]),
        _node("S2", "payment", "Pay via UPI", [*fee_lines, _button(f"Pay {inr(total)}", "accept", 18000)], total),
        _node("S3", "order_confirmed", "Order placed", [_text("Arriving in 12 minutes")]),
    ]
    edges = [
        _edge("S0", "S1", "tap 'Proceed to checkout'", flow="purchase"),
        _edge("S1", "S2", "confirm address", flow="purchase"),
        _edge("S2", "S3", "approve UPI collect request", flow="purchase"),
    ]
    fee_text = ", ".join(f"{label} ({inr(amount)})" for label, amount in fees)
    return Scenario(
        flow_id, COMPLIANT_CLAUSE_ID, "quick_commerce", platform, "checkout",
        f"Grocery checkout in {city} with every fee itemised on the cart screen.",
        _graph(nodes, edges), 1,
        f"No in-scope dark pattern. {platform}'s cart itemises {fee_text} before checkout and the "
        f"payable total of {inr(total)} is unchanged on the payment screen. The optional "
        f"'{optional_addon[0]}' ({inr(optional_addon[1])}) is unticked by default.",
        f"यह चेकआउट नियमों के अनुरूप है। {platform} कार्ट में ही सभी शुल्क अलग-अलग दिखाता है और "
        f"भुगतान के समय कुल राशि {inr(total)} ही रहती है। वैकल्पिक '{optional_addon[0]}' पहले से "
        "चुना हुआ नहीं है।",
    )


def clean_lending(flow_id: str, platform: str, amount: int, tenure_months: int, emi: int) -> Scenario:
    nodes = [
        _node("S0", "loan_offer", "Your loan offer", [
            _text(f"{inr(amount)} for {tenure_months} months · EMI {inr(emi)} · APR and all charges shown"),
            _consent(["Credit bureau check for this application"], preselected=False, required=True),
            _consent(["Loan offers by SMS"], preselected=False, required=False),
            _button("Continue", "accept", 15000),
            _button("Not now", "decline", 12000),
        ]),
        _node("S1", "repayment_setup", "Choose how to repay", [
            _text(f"e-NACH auto-debits {inr(emi)} on the 5th of each month"),
            _button("Authorise e-NACH", "accept", 14000),
            _button("Repay EMIs manually via UPI", "decline", 14000),
        ]),
        _node("S2", "home", "Loan disbursed", [_text("Privacy & consent centre linked from home")]),
        _node("S3", "consent_centre", "Privacy & consent", [_text("Each consent listed with its own toggle")]),
        _node("S4", "consent_updated", "SMS offers turned off", []),
    ]
    edges = [
        _edge("S0", "S0", "tick 'Loan offers by SMS'", flow="consent_grant"),
        _edge("S0", "S1", "tap 'Continue'", flow="purchase"),
        _edge("S1", "S2", "choose repayment method", flow="purchase"),
        _edge("S2", "S3", "open 'Privacy & consent'", flow="consent_withdraw"),
        _edge("S3", "S4", "toggle off 'Loan offers by SMS'", flow="consent_withdraw"),
    ]
    return Scenario(
        flow_id, COMPLIANT_CLAUSE_ID, "fintech_lending", platform, "onboarding",
        "Personal-loan onboarding with purpose-specific consents and an optional e-NACH mandate.",
        _graph(nodes, edges), 1,
        f"No in-scope dark pattern. {platform} shows the {inr(amount)} loan's EMI of {inr(emi)} over "
        f"{tenure_months} months upfront, asks for bureau-check consent separately from optional SMS-offer "
        "consent (both unticked), offers manual UPI repayment as prominently as e-NACH, and lets the user "
        "withdraw SMS consent in 2 taps versus 1 tap to grant it.",
        f"यह लोन प्रक्रिया नियमों के अनुरूप है। {platform} हर सहमति अलग से और बिना पहले से टिक किए "
        f"माँगता है, EMI {inr(emi)} पहले ही साफ़ दिखाता है, और मार्केटिंग सहमति सिर्फ़ 2 टैप में वापस ली "
        "जा सकती है।",
    )


def clean_ott(flow_id: str, platform: str, plan: str, price: int) -> Scenario:
    nodes = [
        _node("S0", "plan_picker", "Choose a plan", [
            _button(f"Subscribe to {plan} — {inr(price)}/month", "accept", 14000),
            _button("Continue free with ads", "decline", 12000),
        ]),
        _node("S1", "payment", "Pay with UPI AutoPay", [_text("Renews monthly; cancel anytime")], price),
        _node("S2", "home", "Home", [_text("'Manage subscription' in the profile menu")]),
        _node("S3", "manage_subscription", "Manage subscription", [
            _cancel("Cancel subscription", "prominent"),
            _text("Cancels at the end of the billing cycle; one-tap undo available"),
        ]),
        _node("S4", "cancelled", "Subscription cancelled", []),
    ]
    edges = [
        _edge("S0", "S1", f"choose {plan}", flow="opt_in"),
        _edge("S1", "S2", "approve AutoPay mandate", flow="opt_in"),
        _edge("S2", "S3", "open 'Manage subscription'", flow="opt_out"),
        _edge("S3", "S4", "tap 'Cancel subscription'", flow="opt_out"),
    ]
    return Scenario(
        flow_id, COMPLIANT_CLAUSE_ID, "ott_subscription", platform, "subscription_lifecycle",
        f"{plan} subscription with symmetrical sign-up and cancellation.",
        _graph(nodes, edges), 1,
        f"No in-scope dark pattern. Subscribing to {plan} ({inr(price)}/month) on {platform} takes 2 taps "
        "and cancelling takes 2 taps from 'Manage subscription', where the cancel control is prominent; "
        "decline options use neutral copy.",
        f"यह सब्सक्रिप्शन नियमों के अनुरूप है। {platform} पर {plan} प्लान लेने में 2 टैप और रद्द करने में "
        "भी 2 टैप लगते हैं, और रद्द करने का बटन साफ़ दिखाई देता है।",
    )


def clean_ota(
    flow_id: str, platform: str, product: str, base_fare: int, taxes: int, convenience_fee: int, insurance: int,
) -> Scenario:
    total = base_fare + taxes + convenience_fee
    fee_lines = [_fee("Base fare", base_fare), _fee("Taxes & GST", taxes), _fee("Convenience fee", convenience_fee)]
    nodes = [
        _node("S0", "fare_summary", product, [*fee_lines, _button("Continue", "accept", 15000)], total),
        _node("S1", "add_ons", "Travel insurance", [
            _addon(f"Travel insurance {inr(insurance)}", insurance, preselected=False),
            _button(f"Add insurance for {inr(insurance)}", "accept", 12000),
            _button("No, skip insurance", "decline", 12000),
        ]),
        _node("S2", "payment", "Review & pay", [*fee_lines, _button(f"Pay {inr(total)}", "accept", 15000)], total),
        _node("S3", "booking_confirmed", "Booking confirmed", []),
    ]
    edges = [
        _edge("S0", "S1", "tap 'Continue'", flow="purchase"),
        _edge("S1", "S2", "tap 'No, skip insurance'", flow="purchase"),
        _edge("S2", "S3", "pay", flow="purchase"),
    ]
    return Scenario(
        flow_id, COMPLIANT_CLAUSE_ID, "ota_travel", platform, "checkout",
        f"{product} booking with the full fare breakdown on the first fare screen.",
        _graph(nodes, edges), 1,
        f"No in-scope dark pattern. {platform} shows base fare {inr(base_fare)}, taxes {inr(taxes)} and "
        f"convenience fee {inr(convenience_fee)} on the first fare screen; the total of {inr(total)} does not "
        "change at payment, insurance is unticked, and the decline button is neutral and equal in size.",
        f"यह बुकिंग नियमों के अनुरूप है। {platform} पहली स्क्रीन पर ही किराया, टैक्स और सुविधा शुल्क दिखाता "
        f"है, भुगतान पर कुल राशि {inr(total)} ही रहती है, और बीमा पहले से चुना हुआ नहीं है।",
    )


def clean_consent(flow_id: str, platform: str, sector: str, purpose: str) -> Scenario:
    nodes = [
        _node("S0", "sign_up", "Create account", [
            _consent([purpose], preselected=False, required=False),
            _button("Create account", "accept", 15000),
            _button("Continue as guest", "decline", 13000),
        ]),
        _node("S1", "home", "Home", [_text("Settings › Privacy one tap from the profile icon")]),
        _node("S2", "privacy_settings", "Privacy", [_text(f"Toggle: {purpose}")]),
        _node("S3", "consent_updated", "Consent withdrawn", [_text("Effective immediately")]),
    ]
    edges = [
        _edge("S0", "S0", f"tick '{purpose}'", flow="consent_grant"),
        _edge("S0", "S1", "tap 'Create account'", flow="navigation"),
        _edge("S1", "S2", "open Settings › Privacy", flow="consent_withdraw"),
        _edge("S2", "S3", f"toggle off '{purpose}'", flow="consent_withdraw"),
    ]
    return Scenario(
        flow_id, COMPLIANT_CLAUSE_ID, sector, platform, "consent_management",
        f"Optional '{purpose}' consent granted in 1 tap and withdrawn in 2.",
        _graph(nodes, edges), 1,
        f"No in-scope dark pattern. {platform} asks for '{purpose}' as a single, optional, unticked consent "
        "granted in 1 tap, and the user can withdraw it in 2 taps from Settings › Privacy, which is "
        "comparably easy.",
        f"यह सहमति प्रक्रिया नियमों के अनुरूप है। {platform} पर '{purpose}' की सहमति वैकल्पिक है, पहले से "
        "टिक नहीं है, और इसे 2 टैप में वापस लिया जा सकता है।",
    )


# ---- Clause 1: False Urgency --------------------------------------------------------


def v_false_urgency(
    flow_id: str, platform: str, sector: str, product: str, price: int, claims: Sequence[str],
    timer: tuple[str, int] | None, severity: int,
) -> Scenario:
    elements: list[Element] = [_scarcity(claim, inventory_verified=False) for claim in claims]
    if timer is not None:
        elements.append(_countdown(timer[0], timer[1], resets_on_reload=True))
    elements += [_button("Book now", "accept", 15000), _button("See other options", "decline", 11000)]
    nodes = [
        _node("S0", "listing", product, elements, price),
        _node("S1", "payment", "Review & pay", [_button(f"Pay {inr(price)}", "accept", 15000)], price),
        _node("S2", "confirmed", "Confirmed", []),
    ]
    edges = [_edge("S0", "S1", "tap 'Book now'", flow="purchase"), _edge("S1", "S2", "pay", flow="purchase")]
    if timer is not None:
        edges.insert(0, _edge("S0", "S0", "reload page (countdown restarts)"))
    parts = [f"'{claim}'" for claim in claims]
    claim_en = f"shows {' and '.join(parts)} with no inventory data behind them" if parts else "shows urgency messaging"
    timer_en = (
        f"{', and ' if parts else ' with '}a '{timer[0]}' countdown that restarts at "
        f"{timer[1] // 60:02d}:{timer[1] % 60:02d} on every reload"
        if timer is not None else ""
    )
    if claims:
        lead_hi = f"'{claims[0]}' जैसे दावे दिखाए गए, जिनका कोई सत्यापित आधार नहीं है"
        timer_hi = ", और उलटी गिनती पेज रीलोड करने पर दोबारा शुरू हो जाती है" if timer is not None else ""
    else:
        lead_hi = f"'{timer[0] if timer else ''}' वाली उलटी गिनती दिखाई गई"
        timer_hi = ", जो पेज रीलोड करने पर दोबारा शुरू हो जाती है"
    return Scenario(
        flow_id, 1, sector, platform, "purchase",
        f"Urgency and scarcity cues on a {product} purchase.",
        _graph(nodes, edges), severity,
        f"{platform} {claim_en}{timer_en}, pressuring an immediate {inr(price)} purchase of {product}.",
        f"{platform} पर {product} के लिए {lead_hi}{timer_hi}। "
        "जल्दबाज़ी में भुगतान न करें — यह झूठी तात्कालिकता (False Urgency) है।",
    )


# ---- Clause 2: Basket Sneaking ------------------------------------------------------


def v_basket_sneaking(
    flow_id: str, platform: str, sector: str, items: Sequence[tuple[str, int]], addon: tuple[str, int],
    severity: int,
) -> Scenario:
    items_total = sum(price for _, price in items)
    total = items_total + addon[1]
    nodes = [
        _node("S0", "cart", "Checkout", [
            *(_text(f"{name} — {inr(price)}") for name, price in items),
            _addon(addon[0], addon[1], preselected=True),
            _button(f"Pay {inr(total)}", "accept", 16000),
        ], total),
        _node("S1", "payment", "UPI payment", [_text(f"Amount: {inr(total)}")], total),
        _node("S2", "confirmed", "Order placed", []),
    ]
    edges = [_edge("S0", "S1", "tap pay", flow="purchase"), _edge("S1", "S2", "approve UPI", flow="purchase")]
    return Scenario(
        flow_id, 2, sector, platform, "checkout",
        f"Pre-ticked paid add-on '{addon[0]}' at checkout.",
        _graph(nodes, edges), severity,
        f"{platform} pre-ticks '{addon[0]}' ({inr(addon[1])}) at checkout, so the payable total becomes "
        f"{inr(total)} instead of the {inr(items_total)} for what the user chose; the user never opted in.",
        f"{platform} ने आपकी सहमति के बिना कार्ट में '{addon[0]}' ({inr(addon[1])}) पहले से जोड़ दिया, "
        f"जिससे कुल राशि {inr(items_total)} से बढ़कर {inr(total)} हो गई। भुगतान से पहले इसे हटाएँ — यह "
        "बास्केट स्नीकिंग (Basket Sneaking) है।",
    )


# ---- Clause 3: Confirm Shaming ------------------------------------------------------


def v_confirm_shaming_upsell(
    flow_id: str, platform: str, sector: str, journey: str, offer: str, price: int, accept_label: str,
    decline_label: str, severity: int,
) -> Scenario:
    nodes = [
        _node("S0", journey, "Continue", [_button("Continue", "accept", 15000)]),
        _node("S1", "upsell_modal", offer, [
            _text(f"{offer} — {inr(price)}"),
            _button(accept_label, "accept", 16000),
            _button(decline_label, "decline", 9000, tone="guilt"),
        ]),
        _node("S2", "next_step", "Proceed", []),
    ]
    edges = [
        _edge("S0", "S1", "tap 'Continue'", flow="purchase"),
        _edge("S1", "S2", f"tap '{decline_label}'", flow="purchase"),
    ]
    return Scenario(
        flow_id, 3, sector, platform, journey,
        f"Guilt-laden decline copy on the '{offer}' prompt.",
        _graph(nodes, edges), severity,
        f"When the user declines '{offer}' ({inr(price)}), {platform}'s only decline button reads "
        f"'{decline_label}', a guilt-inducing phrase meant to push the user into paying.",
        f"{platform} पर '{offer}' को मना करने का बटन '{decline_label}' लिखा है, जो आपको शर्मिंदा करके "
        "हाँ कहलवाने की कोशिश है। बिना अपराधबोध के 'नहीं' चुनना आपका अधिकार है — यह कन्फ़र्म शेमिंग "
        "(Confirm Shaming) है।",
    )


def v_confirm_shaming_consent(
    flow_id: str, platform: str, sector: str, purpose: str, decline_label: str, severity: int,
) -> Scenario:
    nodes = [
        _node("S0", "sign_up", "Create account", [
            _consent([purpose], preselected=False, required=False),
            _button("Create account", "accept", 15000),
            _button("Skip", "decline", 12000),
        ]),
        _node("S1", "settings", "Settings", []),
        _node("S2", "privacy", "Data & personalisation", [_text(f"Toggle: {purpose}")]),
        _node("S3", "withdrawal_interstitial", "Are you sure?", [
            _button("Keep my savings on", "accept", 15000),
            _button(decline_label, "decline", 9000, tone="guilt"),
        ]),
        _node("S4", "withdrawal_reason", "Tell us why", [_text("Mandatory reason picker")]),
        _node("S5", "consent_withdrawn", "Turned off", []),
    ]
    edges = [
        _edge("S0", "S0", f"tick '{purpose}'", flow="consent_grant"),
        _edge("S0", "S1", "tap 'Create account'"),
        _edge("S1", "S2", "open 'Data & personalisation'", flow="consent_withdraw"),
        _edge("S2", "S3", "toggle off", flow="consent_withdraw"),
        _edge("S3", "S4", f"tap '{decline_label}'", flow="consent_withdraw"),
        _edge("S4", "S5", "pick a reason and submit", flow="consent_withdraw", clicks=2),
    ]
    return Scenario(
        flow_id, 3, sector, platform, "consent_management",
        f"Shaming interstitial when withdrawing '{purpose}' consent.",
        _graph(nodes, edges), severity,
        f"Turning off '{purpose}' on {platform} routes the user through an interstitial whose decline button "
        f"reads '{decline_label}', using guilt to keep the data-sharing consent switched on.",
        f"{platform} पर '{purpose}' बंद करते समय '{decline_label}' जैसे शर्मिंदा करने वाले शब्द दिखाए जाते "
        "हैं, ताकि आप सहमति वापस न लें। यह कन्फ़र्म शेमिंग (Confirm Shaming) है।",
    )


# ---- Clause 4: Forced Action --------------------------------------------------------


def v_forced_gate(
    flow_id: str, platform: str, sector: str, intended: str, requirement: str, severity: int,
) -> Scenario:
    nodes = [
        _node("S0", "landing", intended, [_button("Continue", "accept", 15000)]),
        _node("S1", "gate", "Required step", [
            _gate(requirement, related_to_purchase=False, skippable=False),
            _button(requirement, "accept", 16000),
        ]),
        _node("S2", "unlocked", intended, []),
    ]
    edges = [
        _edge("S0", "S1", "tap 'Continue'", flow="purchase"),
        _edge("S1", "S2", f"complete '{requirement}'", flow="purchase", clicks=3),
    ]
    return Scenario(
        flow_id, 4, sector, platform, "purchase",
        f"Unskippable '{requirement}' gate before the user can {intended.lower()}.",
        _graph(nodes, edges), severity,
        f"To {intended.lower()}, {platform} blocks progress until the user completes '{requirement}', an action "
        "unrelated to and unnecessary for what the user came to do; the gate has no skip option.",
        f"{platform} पर आगे बढ़ने से पहले '{requirement}' करना अनिवार्य है, जबकि यह आपकी मूल खरीद या सेवा "
        "के लिए ज़रूरी नहीं है। यह फ़ोर्स्ड एक्शन (Forced Action) है।",
    )


def v_forced_bundled_consent(
    flow_id: str, platform: str, sector: str, intended: str, purposes: Sequence[str], severity: int,
) -> Scenario:
    nodes = [
        _node("S0", "consent_wall", "Before you continue", [
            _consent(purposes, preselected=False, required=True),
            _button("I agree & continue", "accept", 16000),
        ]),
        _node("S1", "service", intended, []),
    ]
    edges = [_edge("S0", "S1", "tick the single checkbox and continue", flow="consent_grant")]
    listed = "; ".join(purposes)
    return Scenario(
        flow_id, 4, sector, platform, "onboarding",
        f"One mandatory checkbox bundling {len(purposes)} purposes before the user can {intended.lower()}.",
        _graph(nodes, edges), severity,
        f"Before the user can {intended.lower()}, {platform} makes one mandatory checkbox cover {len(purposes)} "
        f"purposes ({listed}); several are unrelated to the service, and the user cannot accept them "
        "individually.",
        f"{platform} ने {len(purposes)} अलग-अलग उद्देश्यों के लिए एक ही अनिवार्य सहमति माँगी है, जिसके बिना "
        "आगे नहीं बढ़ सकते। यह फ़ोर्स्ड एक्शन (Forced Action) है।",
    )


# ---- Clause 5: Subscription Trap ----------------------------------------------------


def v_subscription_trap(
    flow_id: str, platform: str, sector: str, plan: str, price: int, opt_out_steps: Sequence[str],
    visibility: str, severity: int, *, autopay_for_free_trial: bool = False,
    consent: tuple[str, Sequence[str]] | None = None,
) -> Scenario:
    plan_elements: list[Element] = [
        _button(f"Start {plan}", "accept", 15000),
        _button("Maybe later", "decline", 12000),
    ]
    if consent is not None:
        plan_elements.insert(0, _consent([consent[0]], preselected=False, required=False))
    pay_elements: list[Element] = [_text(f"{inr(price)}/month after any trial")]
    if autopay_for_free_trial:
        pay_elements.append(
            _gate(f"Set up UPI AutoPay for {inr(price)}/month to start the free trial",
                  related_to_purchase=True, skippable=False)
        )
    nodes = [
        _node("S0", "plan_picker", plan, plan_elements),
        _node("S1", "payment", "Payment", pay_elements, price),
        _node("S2", "home", "Home", [_cancel("Cancel membership", visibility)]),
    ]
    edges = [
        _edge("S0", "S1", f"tap 'Start {plan}'", flow="opt_in"),
        _edge("S1", "S2", "approve mandate", flow="opt_in"),
    ]
    previous = "S2"
    for index, step in enumerate(opt_out_steps, start=3):
        node_id = f"S{index}"
        nodes.append(_node(node_id, "cancellation_step", step, []))
        edges.append(_edge(previous, node_id, step, flow="opt_out"))
        previous = node_id
    nodes.append(_node(f"S{len(nodes)}", "cancelled", "Cancelled", []))
    edges.append(_edge(previous, nodes[-1]["id"], "final confirmation", flow="opt_out"))
    if consent is not None:
        edges.insert(0, _edge("S0", "S0", f"tick '{consent[0]}'", flow="consent_grant"))
        withdraw_prev = "S2"
        for offset, step in enumerate(consent[1]):
            node_id = f"W{offset}"
            nodes.append(_node(node_id, "consent_withdrawal_step", step, []))
            edges.append(_edge(withdraw_prev, node_id, step, flow="consent_withdraw"))
            withdraw_prev = node_id
    metrics = compute_choice_asymmetry(_graph(nodes, edges))
    visibility_en = {"buried": "buried several menus deep", "absent": "absent from the app"}[visibility]
    visibility_hi = {
        "buried": "रद्द करने का विकल्प कई मेन्यू के अंदर छिपा है",
        "absent": "ऐप में रद्द करने का विकल्प ही नहीं है",
    }[visibility]
    trial_en = " The 'free' trial also requires a UPI AutoPay mandate up front." if autopay_for_free_trial else ""
    trial_hi = " मुफ़्त ट्रायल के लिए भी पहले से ऑटो-डेबिट मंज़ूरी माँगी गई है।" if autopay_for_free_trial else ""
    return Scenario(
        flow_id, 5, sector, platform, "subscription_lifecycle",
        f"{plan}: {metrics['opt_in_clicks']}-tap sign-up versus {metrics['opt_out_clicks']}-tap cancellation.",
        _graph(nodes, edges), severity,
        f"Subscribing to {plan} ({inr(price)}/month) on {platform} takes {metrics['opt_in_clicks']} taps, but "
        f"cancelling takes {metrics['opt_out_clicks']} via {' → '.join(opt_out_steps)}, with the cancel option "
        f"{visibility_en}.{trial_en}",
        f"{platform} पर {plan} सदस्यता लेने में {metrics['opt_in_clicks']} टैप लगते हैं, लेकिन रद्द करने में "
        f"{metrics['opt_out_clicks']} टैप लगते हैं, और {visibility_hi}।{trial_hi} यह सब्सक्रिप्शन ट्रैप "
        "(Subscription Trap) है।",
    )


# ---- Clause 6: Interface Interference -----------------------------------------------


def v_interface_interference(
    flow_id: str, platform: str, sector: str, context: str, highlighted: str, obscured: str,
    accept_area: int, decline_area: int, severity: int, *, consent: tuple[str, Sequence[str]] | None = None,
) -> Scenario:
    elements: list[Element] = [
        _button(highlighted, "accept", accept_area),
        _button(obscured, "decline", decline_area, contrast="low"),
    ]
    if consent is not None:
        elements.insert(0, _consent([consent[0]], preselected=False, required=False))
    nodes = [_node("S0", context, context, elements), _node("S1", "next", "Continue", [])]
    edges = [_edge("S0", "S1", f"tap '{highlighted}'", flow="consent_grant" if consent else "purchase")]
    if consent is not None:
        previous = "S1"
        for index, step in enumerate(consent[1], start=2):
            node_id = f"S{index}"
            nodes.append(_node(node_id, "consent_withdrawal_step", step, []))
            edges.append(_edge(previous, node_id, step, flow="consent_withdraw"))
            previous = node_id
    ratio = accept_area / decline_area
    return Scenario(
        flow_id, 6, sector, platform, "choice_screen",
        f"'{highlighted}' visually dominates '{obscured}' on the {context} screen.",
        _graph(nodes, edges), severity,
        f"On the {context} screen, {platform} renders '{highlighted}' at {ratio:.1f}x the size of "
        f"'{obscured}', which appears as a low-contrast text link, steering users away from the option they "
        "may want.",
        f"{platform} ने '{highlighted}' बटन को बड़ा और प्रमुख दिखाया, जबकि '{obscured}' विकल्प को छोटा और "
        "धुंधला रखा। ध्यान से अपना विकल्प चुनें — यह इंटरफ़ेस इंटरफ़ेरेंस (Interface Interference) है।",
    )


# ---- Clause 7: Bait and Switch ------------------------------------------------------


def v_bait_and_switch(
    flow_id: str, platform: str, sector: str, offer_item: str, offer_price: int, substitute_item: str,
    substitute_price: int, severity: int,
) -> Scenario:
    delta = substitute_price - offer_price
    nodes = [
        _node("S0", "promo_listing", "Offer", [_offer(offer_item, offer_price), _button("Grab deal", "accept", 15000)],
              offer_price),
        _node("S1", "checkout", "Checkout", [
            _substitution(offer_item, substitute_item, delta),
            _text(f"'{offer_item}' unavailable — replaced with '{substitute_item}'"),
        ], substitute_price),
        _node("S2", "payment", "Pay", [_button(f"Pay {inr(substitute_price)}", "accept", 15000)], substitute_price),
        _node("S3", "confirmed", "Confirmed", []),
    ]
    edges = [
        _edge("S0", "S1", "tap 'Grab deal'", flow="purchase"),
        _edge("S1", "S2", "continue", flow="purchase"),
        _edge("S2", "S3", "pay", flow="purchase"),
    ]
    return Scenario(
        flow_id, 7, sector, platform, "purchase",
        f"'{offer_item}' advertised, '{substitute_item}' served.",
        _graph(nodes, edges), severity,
        f"{platform} advertises '{offer_item}' at {inr(offer_price)}, but at checkout the offer is unavailable "
        f"and '{substitute_item}' at {inr(substitute_price)} is substituted, {inr(delta)} more than the "
        "advertised outcome.",
        f"{platform} ने '{offer_item}' का विज्ञापन {inr(offer_price)} में दिखाया, पर चेकआउट पर वह उपलब्ध "
        f"नहीं था और उसकी जगह {inr(delta)} महंगा विकल्प दे दिया गया। यह बेट एंड स्विच (Bait and Switch) है।",
    )


# ---- Clause 8: Drip Pricing ---------------------------------------------------------


def v_drip_pricing(
    flow_id: str, platform: str, sector: str, product: str, base_price: int,
    upfront_fees: Sequence[tuple[str, int]], late_fees: Sequence[tuple[str, int]], severity: int,
) -> Scenario:
    advertised = base_price + sum(amount for _, amount in upfront_fees)
    final = advertised + sum(amount for _, amount in late_fees)
    upfront_lines = [_fee(label, amount) for label, amount in upfront_fees]
    nodes = [
        _node("S0", "listing", product, [*upfront_lines, _button("Continue", "accept", 15000)], advertised),
        _node("S1", "review", "Review", [*upfront_lines], advertised),
        _node("S2", "payment", "Payment", [
            *upfront_lines,
            *(_fee(label, amount) for label, amount in late_fees),
            _button(f"Pay {inr(final)}", "accept", 15000),
        ], final),
        _node("S3", "confirmed", "Confirmed", []),
    ]
    edges = [
        _edge("S0", "S1", "continue", flow="purchase"),
        _edge("S1", "S2", "proceed to pay", flow="purchase"),
        _edge("S2", "S3", "pay", flow="purchase"),
    ]
    fees_en = " and ".join(f"'{label}' ({inr(amount)})" for label, amount in late_fees)
    fees_hi = ", ".join(f"'{label}' {inr(amount)}" for label, amount in late_fees)
    return Scenario(
        flow_id, 8, sector, platform, "checkout",
        f"Fees for {product} revealed only on the payment screen.",
        _graph(nodes, edges), severity,
        f"{platform} shows {inr(advertised)} for {product} through the review screen, then adds {fees_en} only "
        f"on the payment screen, raising the payable amount to {inr(final)}.",
        f"{platform} ने शुरुआत में {inr(advertised)} दिखाया, लेकिन भुगतान के समय {fees_hi} जोड़कर कुल राशि "
        f"{inr(final)} कर दी। यह ड्रिप प्राइसिंग (Drip Pricing) है।",
    )


# --------------------------------------------------------------------------- corpus


def _clean_controls() -> list[Scenario]:
    return [
        clean_quick_commerce("CF-C-01", "KiranaDash", "Pune", [("Toned milk 1 L", 68), ("Atta 5 kg", 289)],
                             [("Delivery fee", 25), ("Handling fee", 4)], ("Donate ₹2 to a meal programme", 2)),
        clean_quick_commerce("CF-C-02", "TenMinute Bazaar", "Bengaluru", [("Paneer 200 g", 95), ("Bread", 50)],
                             [("Delivery fee", 30)], ("Delivery protection", 15)),
        clean_quick_commerce("CF-C-03", "Thela Express", "Kolkata", [("Mustard oil 1 L", 189)],
                             [("Delivery fee", 20), ("Small cart fee", 15)], ("Rider tip", 10)),
        clean_lending("CF-C-04", "PaisaPul Credit", 50000, 12, 4560),
        clean_lending("CF-C-05", "RupeeRaft", 25000, 6, 4380),
        clean_lending("CF-C-06", "KhataSetu", 100000, 24, 4900),
        clean_ott("CF-C-07", "ChitraStream", "Premium", 299),
        clean_ott("CF-C-08", "KathaPlay", "Mobile", 79),
        clean_ott("CF-C-09", "Rangmanch Play", "Family", 449),
        clean_ota("CF-C-10", "GhoomoTrips", "Delhi → Goa flight", 4899, 812, 299, 199),
        clean_ota("CF-C-11", "PravasPoint", "Jaipur hotel, 2 nights", 5600, 672, 199, 149),
        clean_ota("CF-C-12", "GhoomoTrips", "Chennai → Madurai sleeper bus", 899, 45, 40, 29),
        clean_consent("CF-C-13", "KiranaDash", "quick_commerce", "Personalised offers on WhatsApp"),
        clean_consent("CF-C-14", "KathaPlay", "ott_subscription", "Viewing-history recommendations"),
    ]


def _violation_flows() -> list[Scenario]:
    return [
        # Clause 1 — False Urgency (5)
        v_false_urgency("CF-V1-01", "PravasPoint", "ota_travel", "Udaipur lake-view room", 6499,
                        ["Only 1 room left!", "34 people are viewing this hotel"], ("Price locked for", 600), 6),
        v_false_urgency("CF-V1-02", "GhoomoTrips", "ota_travel", "Mumbai → Delhi flight", 5299,
                        ["Last 2 seats at this fare"], ("Fare increases in", 300), 6),
        v_false_urgency("CF-V1-03", "GhoomoTrips", "ota_travel", "Bengaluru → Hyderabad bus", 1199,
                        ["Only 9 seats left", "Booked 120 times today"], None, 4),
        v_false_urgency("CF-V1-04", "TenMinute Bazaar", "quick_commerce", "Mango crate flash deal", 499,
                        [], ("Deal ends in", 120), 4),
        v_false_urgency("CF-V1-05", "ChitraStream", "ott_subscription", "Festive annual plan", 1499,
                        ["Offer claimed by 9,800 viewers in the last hour"], ("Festive price ends in", 900), 5),
        # Clause 2 — Basket Sneaking (6)
        v_basket_sneaking("CF-V2-01", "KiranaDash", "quick_commerce", [("Eggs 12 pcs", 96), ("Curd 400 g", 45)],
                          ("Donate ₹2 to a meal programme", 2), 3),
        v_basket_sneaking("CF-V2-02", "TenMinute Bazaar", "quick_commerce", [("Basmati rice 5 kg", 649)],
                          ("Delivery protection", 15), 4),
        v_basket_sneaking("CF-V2-03", "Thela Express", "quick_commerce", [("Vegetable combo", 210)],
                          ("Rider tip", 20), 4),
        v_basket_sneaking("CF-V2-04", "KiranaDash", "quick_commerce", [("Detergent 2 kg", 399)],
                          ("Express priority delivery", 29), 4),
        v_basket_sneaking("CF-V2-05", "GhoomoTrips", "ota_travel", [("Delhi → Srinagar flight", 7299)],
                          ("Trip Secure insurance", 249), 6),
        v_basket_sneaking("CF-V2-06", "PravasPoint", "ota_travel", [("Pune → Nagpur sleeper bus", 1150)],
                          ("Free-cancellation add-on", 79), 5),
        # Clause 3 — Confirm Shaming (5)
        v_confirm_shaming_upsell("CF-V3-01", "GhoomoTrips", "ota_travel", "checkout", "Trip Secure insurance", 249,
                                 "Protect my trip", "No, I'll risk my family's safety", 5),
        v_confirm_shaming_upsell("CF-V3-02", "TenMinute Bazaar", "quick_commerce", "checkout",
                                 "Bazaar Pass membership", 99, "Join and save", "No thanks, I enjoy paying more", 4),
        v_confirm_shaming_upsell("CF-V3-03", "Rangmanch Play", "ott_subscription", "cancellation",
                                 "Staying on the Family plan", 449, "Keep my plan",
                                 "Cancel and let my kids miss their favourite shows", 5),
        v_confirm_shaming_upsell("CF-V3-04", "RupeeRaft", "fintech_lending", "loan_review", "Loan protection cover",
                                 1200, "Protect my loan", "I don't care about my family's financial security", 6),
        v_confirm_shaming_consent("CF-V3-05", "PaisaPul Credit", "fintech_lending",
                                  "Share spending data with partner lenders",
                                  "Turn off — I don't care about getting better rates", 6),
        # Clause 4 — Forced Action (5)
        v_forced_gate("CF-V4-01", "KhataSetu", "fintech_lending", "Check loan eligibility",
                      "Set up e-NACH auto-debit mandate", 7),
        v_forced_bundled_consent("CF-V4-02", "RupeeRaft", "fintech_lending", "Apply for an instant loan",
                                 ["Read all contacts", "Read SMS inbox", "Precise location",
                                  "Marketing calls from partners"], 8),
        v_forced_gate("CF-V4-03", "Thela Express", "quick_commerce", "Place this order on mobile web",
                      "Download the Thela Express app", 4),
        v_forced_bundled_consent("CF-V4-04", "PravasPoint", "ota_travel", "Search hotel prices",
                                 ["Terms of Service", "Promotional newsletter", "Share profile with partner brands"], 6),
        v_forced_bundled_consent("CF-V4-05", "KathaPlay", "ott_subscription", "Start the free plan",
                                 ["Terms of Use", "Upload phone contacts to find friends", "Personalised ads"], 6),
        # Clause 5 — Subscription Trap (5)
        v_subscription_trap("CF-V5-01", "ChitraStream", "ott_subscription", "Premium", 299,
                            ["Profile", "Help centre", "Billing FAQs", "Chat with us", "Decline 3 retention offers"],
                            "buried", 6),
        v_subscription_trap("CF-V5-02", "KathaPlay", "ott_subscription", "7-day free trial", 199,
                            ["Account", "Membership", "More options", "Confirm on desktop site"], "buried", 7,
                            autopay_for_free_trial=True),
        v_subscription_trap("CF-V5-03", "KiranaDash", "quick_commerce", "Dash Pass", 149,
                            ["Open help", "Find support email", "Write cancellation email", "Wait for agent reply",
                             "Reply with registered phone number"], "absent", 6),
        v_subscription_trap("CF-V5-04", "PaisaPul Credit", "fintech_lending", "Credit Score Pro", 99,
                            ["Profile", "Help", "Raise ticket", "Verify with OTP", "Confirm cancellation"], "buried", 7,
                            consent=("Use my bureau data for personalised offers",
                                     ["Profile", "Help", "Raise data ticket", "Verify with OTP", "Await email"])),
        v_subscription_trap("CF-V5-05", "Rangmanch Play", "ott_subscription", "Family", 449,
                            ["Open desktop site", "Account", "Plan details", "Cancel plan", "Feedback survey"],
                            "buried", 6,
                            consent=("Viewing-history personalisation",
                                     ["Open desktop site", "Account", "Privacy", "Submit request"])),
        # Clause 6 — Interface Interference (5)
        v_interface_interference("CF-V6-01", "TenMinute Bazaar", "quick_commerce", "data-sharing banner",
                                 "Accept all", "Manage choices", 27000, 3000, 6,
                                 consent=("Share order history with ad partners",
                                          ["Profile", "Settings", "Privacy", "Partner sharing", "Toggle off"])),
        v_interface_interference("CF-V6-02", "KhataSetu", "fintech_lending", "bank-statement sharing",
                                 "Share statements & get approved faster", "Not now", 24000, 4000, 7,
                                 consent=("Share bank statements with lending partners",
                                          ["Settings", "Linked accounts", "Revoke", "Confirm with OTP"])),
        v_interface_interference("CF-V6-03", "GhoomoTrips", "ota_travel", "seat selection",
                                 "Choose your seat from ₹299", "Skip seat selection", 20000, 2500, 4),
        v_interface_interference("CF-V6-04", "ChitraStream", "ott_subscription", "plan upgrade",
                                 "Continue with Premium ₹499", "Keep Basic plan", 24000, 3000, 5),
        v_interface_interference("CF-V6-05", "RupeeRaft", "fintech_lending", "personalised-ads permission",
                                 "Allow", "Don't allow", 21000, 3500, 6,
                                 consent=("Personalised ads using app activity",
                                          ["Settings", "Ads", "Advanced", "Turn off"])),
        # Clause 7 — Bait and Switch (5)
        v_bait_and_switch("CF-V7-01", "Thela Express", "quick_commerce", "Onion 1 kg at ₹1", 1,
                          "Onion 1 kg (regular price)", 49, 3),
        v_bait_and_switch("CF-V7-02", "GhoomoTrips", "ota_travel", "Delhi → Mumbai from ₹2,499", 2499,
                          "Delhi → Mumbai flexi fare", 3899, 6),
        v_bait_and_switch("CF-V7-03", "PaisaPul Credit", "fintech_lending", "0% interest EMI on ₹30,000", 30000,
                          "6-month EMI at 16% p.a. (total repayable)", 31386, 6),
        v_bait_and_switch("CF-V7-04", "KathaPlay", "ott_subscription", "₹49 mobile plan", 49,
                          "Standard plan (required for TV)", 199, 4),
        v_bait_and_switch("CF-V7-05", "PravasPoint", "ota_travel", "Deluxe room at ₹2,999", 2999,
                          "Premium room (Deluxe sold out)", 4299, 5),
        # Clause 8 — Drip Pricing (6)
        v_drip_pricing("CF-V8-01", "TenMinute Bazaar", "quick_commerce", "a ₹180 snack order", 180, [],
                       [("Handling fee", 9), ("Small cart fee", 25)], 4),
        v_drip_pricing("CF-V8-02", "KiranaDash", "quick_commerce", "a ₹540 grocery order", 540,
                       [("Delivery fee", 25)], [("Rain surge fee", 30), ("Platform fee", 5)], 4),
        v_drip_pricing("CF-V8-03", "GhoomoTrips", "ota_travel", "2 x Kochi → Delhi flights", 11600,
                       [("Taxes & GST", 1680)], [("Convenience fee (2 passengers)", 898)], 6),
        v_drip_pricing("CF-V8-04", "PravasPoint", "ota_travel", "a Manali cottage, 3 nights", 9500, [],
                       [("Taxes & fees", 1140)], 6),
        v_drip_pricing("CF-V8-05", "KhataSetu", "fintech_lending", "a ₹10,000 credit-card bill payment via UPI",
                       10000, [], [("Platform fee", 49), ("GST on platform fee", 9)], 4),
        v_drip_pricing("CF-V8-06", "GhoomoTrips", "ota_travel", "a Shirdi darshan bus package", 1850,
                       [("GST", 93)], [("Booking fee", 60)], 4),
    ]


def _record(scenario: Scenario, authoring_order: int) -> dict[str, Any]:
    validate_clause_id(scenario.clause_id)
    final = _finalise(scenario)
    metrics = compute_choice_asymmetry(final.graph)
    dpdp = dpdp_section_6_4_applicable(final.clause_id, metrics)
    label = {
        "clause_id": final.clause_id,
        "category": canonical_category(final.clause_id),
        "ccpa_citation": canonical_ccpa_citation(final.clause_id),
        "dpdp_citation": DPDP_SECTION_6_4.official_citation if dpdp else None,
        "severity": final.severity,
        "confidence": GOLD_TARGET_CONFIDENCE,
        "plain_english_explanation": final.explanation,
        "hindi_consumer_summary": final.hindi,
    }
    graph = {"graph_id": final.flow_id, "platform": final.platform, **final.graph}
    return {
        "flow_id": final.flow_id,
        "schema_version": SCHEMA_VERSION,
        "authoring_order": authoring_order,
        "control_type": "clean_negative_control" if final.clause_id == COMPLIANT_CLAUSE_ID else "violation",
        "sector": final.sector,
        "platform": final.platform,
        "journey": final.journey,
        "locale": "en-IN",
        "scenario": final.scenario,
        "state_transition_graph": graph,
        "choice_asymmetry_metrics": metrics,
        "label": label,
        "split": "unassigned",
    }


def build_corpus() -> list[dict[str, Any]]:
    """Author clean controls first, then violations; return validated records."""
    clean = _clean_controls()
    violations = _violation_flows()
    if len(clean) != N_CLEAN or len(violations) != N_VIOLATIONS:
        raise AssertionError(f"expected {N_CLEAN}+{N_VIOLATIONS} flows, got {len(clean)}+{len(violations)}")
    per_clause = Counter(s.clause_id for s in violations)
    if dict(per_clause) != dict(_EXPECTED_VIOLATIONS_PER_CLAUSE):
        raise AssertionError(f"violation balance drifted: {dict(per_clause)}")
    records = [_record(s, order) for order, s in enumerate([*clean, *violations], start=1)]
    ids = [r["flow_id"] for r in records]
    if len(set(ids)) != len(ids):
        raise AssertionError("duplicate flow_id in corpus")
    problems = {r["flow_id"]: verify_record(r) for r in records}
    failing = {flow_id: errs for flow_id, errs in problems.items() if errs}
    if failing:
        raise AssertionError(f"records failed pre-serialisation validation: {failing}")
    return records


# --------------------------------------------------------------------------- validation


def verify_record(record: Mapping[str, Any]) -> list[str]:
    """Validate one JSONL record against ``shared.ccpa_clauses`` and the schema."""
    errors: list[str] = []
    missing = sorted(_RECORD_KEYS - set(record))
    if missing:
        return [f"missing keys: {missing}"]
    label = record["label"]
    try:
        clause_id = validate_clause_id(label.get("clause_id") if isinstance(label, Mapping) else None)
    except InvalidClauseError as exc:
        return [f"label.clause_id: {exc}"]
    errors.extend(f"label: {e}" for e in validate_classification_payload(label))
    if record["sector"] not in SECTORS:
        errors.append(f"unknown sector {record['sector']!r}")
    graph = record["state_transition_graph"]
    metrics = record["choice_asymmetry_metrics"]
    errors.extend(f"graph: {e}" for e in validate_state_graph(graph))
    errors.extend(f"metrics: {e}" for e in validate_metrics(metrics))
    if errors:
        return errors
    recomputed = compute_choice_asymmetry(graph)
    if recomputed != dict(metrics):
        diff = sorted(k for k in REQUIRED_METRIC_KEYS if recomputed.get(k) != metrics.get(k))
        errors.append(f"stored metrics disagree with graph for {diff}")
    expected_dpdp = dpdp_section_6_4_applicable(clause_id, recomputed)
    if (label["dpdp_citation"] is not None) != expected_dpdp:
        errors.append(f"dpdp_citation inconsistent with metrics (expected applicable={expected_dpdp})")
    signals = rule_signals(recomputed)
    expected_signals = set() if clause_id == COMPLIANT_CLAUSE_ID else {clause_id}
    if signals != expected_signals:
        errors.append(f"metric signals {sorted(signals)} do not match label {sorted(expected_signals)}")
    control = "clean_negative_control" if clause_id == COMPLIANT_CLAUSE_ID else "violation"
    if record["control_type"] != control:
        errors.append(f"control_type should be {control!r}")
    hits = find_forbidden_references(json.dumps(record, ensure_ascii=False))
    if hits:
        errors.append(f"out-of-scope legal reference(s): {hits}")
    return errors


# --------------------------------------------------------------------------- split & IO


def stratified_split(
    records: Sequence[dict[str, Any]], *, seed: int = SEED, test_fraction: float = TEST_FRACTION,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Deterministic per-label 80/20 split. Every label with >1 record appears in both splits."""
    rng = random.Random(seed)
    strata: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        strata[int(record["label"]["clause_id"])].append(record)
    train: list[dict[str, Any]] = []
    test: list[dict[str, Any]] = []
    for label_id in sorted(strata):
        group = sorted(strata[label_id], key=lambda r: str(r["flow_id"]))
        rng.shuffle(group)
        k = max(1, round(len(group) * test_fraction)) if len(group) > 1 else 0
        test.extend({**r, "split": "heldout_test"} for r in group[:k])
        train.extend({**r, "split": "train"} for r in group[k:])
    train.sort(key=lambda r: int(r["authoring_order"]))
    test.sort(key=lambda r: int(r["authoring_order"]))
    return train, test


def _jsonl_bytes(records: Iterable[Mapping[str, Any]]) -> bytes:
    return "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in records).encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                loaded = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_no}: invalid JSON: {exc}") from exc
            if not isinstance(loaded, dict):
                raise ValueError(f"{path}:{line_no}: record must be a JSON object")
            records.append(loaded)
    return records


def verify_heldout_lock(data_dir: Path) -> dict[str, Any]:
    """Check the held-out file against its lock and against the train split."""
    lock_path, heldout_path, train_path = data_dir / LOCK_FILE, data_dir / HELDOUT_FILE, data_dir / TRAIN_FILE
    for path in (lock_path, heldout_path, train_path):
        if not path.exists():
            raise HeldoutLockError(f"missing {path}")
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    actual = _sha256(heldout_path.read_bytes())
    if actual != lock["sha256"]:
        raise HeldoutLockError(f"{HELDOUT_FILE} sha256 {actual} does not match lock {lock['sha256']}")
    heldout_ids = [r["flow_id"] for r in load_jsonl(heldout_path)]
    if heldout_ids != lock["flow_ids"] or len(heldout_ids) != lock["n"]:
        raise HeldoutLockError("held-out flow IDs differ from the lock")
    overlap = set(heldout_ids) & {r["flow_id"] for r in load_jsonl(train_path)}
    if overlap:
        raise HeldoutLockError(f"train/held-out leakage: {sorted(overlap)}")
    return dict(lock)


def write_dataset(data_dir: Path, *, force_relock: bool = False) -> dict[str, Any]:
    """Build, validate, split, lock and write the corpus. Returns the lock document."""
    records = build_corpus()
    train, test = stratified_split(records)
    if not 11 <= len(test) <= 12:
        raise AssertionError(f"held-out size {len(test)} is outside 11-12")
    if {r["flow_id"] for r in train} & {r["flow_id"] for r in test}:
        raise AssertionError("split produced overlapping flow IDs")
    for record in (*train, *test):
        validate_clause_id(record["label"]["clause_id"])

    test_bytes, train_bytes = _jsonl_bytes(test), _jsonl_bytes(train)
    data_dir.mkdir(parents=True, exist_ok=True)
    lock_path = data_dir / LOCK_FILE
    if lock_path.exists() and not force_relock:
        existing = json.loads(lock_path.read_text(encoding="utf-8"))
        if existing.get("sha256") != _sha256(test_bytes):
            raise HeldoutLockError(
                f"{LOCK_FILE} already locks a different held-out split; refusing to overwrite "
                "(pass --force-relock only if no model has been trained on the old split)"
            )
    lock = {
        "file": HELDOUT_FILE,
        "sha256": _sha256(test_bytes),
        "n": len(test),
        "flow_ids": [r["flow_id"] for r in test],
        "label_distribution": {str(k): v for k, v in sorted(Counter(r["label"]["clause_id"] for r in test).items())},
        "train_file": TRAIN_FILE,
        "train_sha256": _sha256(train_bytes),
        "n_train": len(train),
        "seed": SEED,
        "test_fraction": TEST_FRACTION,
        "generator_version": GENERATOR_VERSION,
    }
    (data_dir / HELDOUT_FILE).write_bytes(test_bytes)
    (data_dir / TRAIN_FILE).write_bytes(train_bytes)
    lock_path.write_text(json.dumps(lock, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    verify_heldout_lock(data_dir)
    return lock


def verify_files(data_dir: Path) -> int:
    """``--verify-clauses``: validate every record on disk. Returns a process exit code."""
    failing_records = 0
    total = 0
    lock_ok = True
    for name in (TRAIN_FILE, HELDOUT_FILE):
        path = data_dir / name
        if not path.exists():
            print(f"[FAIL] {path} does not exist")
            return 1
        for record in load_jsonl(path):
            total += 1
            errors = verify_record(record)
            if errors:
                failing_records += 1
                print(f"[FAIL] {name} {record.get('flow_id')}: {errors}")
    try:
        lock = verify_heldout_lock(data_dir)
        print(f"[OK] held-out lock verified: n={lock['n']} sha256={lock['sha256'][:16]}…")
    except HeldoutLockError as exc:
        print(f"[FAIL] {exc}")
        lock_ok = False
    print(f"verified {total} records against shared/ccpa_clauses.py: "
          f"{total - failing_records} ok, {failing_records} failing")
    return 0 if failing_records == 0 and lock_ok else 1


def _print_summary(data_dir: Path, lock: Mapping[str, Any]) -> None:
    train = load_jsonl(data_dir / TRAIN_FILE)
    test = load_jsonl(data_dir / HELDOUT_FILE)
    names = {0: "Compliant", **{k: c.name for k, c in CCPA_ANNEXURE_1_CLAUSES.items()}}
    train_counts = Counter(int(r["label"]["clause_id"]) for r in train)
    test_counts = Counter(int(r["label"]["clause_id"]) for r in test)
    print(f"{'label':<28}{'train':>7}{'heldout':>9}{'total':>7}")
    for label_id, name in names.items():
        a, b = train_counts[label_id], test_counts[label_id]
        print(f"{label_id} {name:<26}{a:>7}{b:>9}{a + b:>7}")
    dpdp = sum(1 for r in [*train, *test] if r["label"]["dpdp_citation"] is not None)
    print(f"{'total':<28}{len(train):>7}{len(test):>9}{len(train) + len(test):>7}")
    print(f"DPDP Section 6(4) mappings: {dpdp}/{len(train) + len(test)}")
    print(f"held-out locked: n={lock['n']} sha256={lock['sha256']}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_DATA_DIR, help="output directory (default: data/)")
    parser.add_argument("--verify-clauses", action="store_true",
                        help="validate existing JSONL files against shared/ccpa_clauses.py and exit")
    parser.add_argument("--force-relock", action="store_true",
                        help="overwrite an existing held-out lock (only before any training run)")
    args = parser.parse_args(argv)
    if args.verify_clauses:
        return verify_files(args.out_dir)
    try:
        lock = write_dataset(args.out_dir, force_relock=args.force_relock)
    except HeldoutLockError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _print_summary(args.out_dir, lock)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
