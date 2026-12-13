"""Single source of truth for every statutory reference used by the pipeline.

Scope
-----
Clauses 1-8 of Annexure 1 ("Specified Dark Patterns") of the *Guidelines for
Prevention and Regulation of Dark Patterns, 2023*, issued by the Central
Consumer Protection Authority (CCPA) under Section 18 of the Consumer
Protection Act, 2019 and notified on 30 November 2023. Guideline 4 prohibits
any person, including any platform, from engaging in a dark pattern practice.
Annexure 1 lists 13 patterns; this engine covers the first eight, in order.

Consent asymmetry (withdrawal harder than grant, or bundled consent that
cannot be withdrawn purpose-by-purpose) is mapped only to the Digital Personal
Data Protection Act, 2023, Section 6(4).

``statutory_definition`` strings are condensed restatements of the Annexure 1
entries, not verbatim Gazette text. Use the Gazette notification for
verbatim quotations in any filing. The Annexure's illustrations are guidance
and not a binding interpretation of law.

Commencement note: MeitY's enforcement notification of November 2025 brings
sub-sections (1) to (8) of Section 6 of the DPDP Act into force eighteen months
after publication, i.e. in May 2027. Before that date a Section 6(4) mapping is
a forward-looking compliance finding, not an enforceable violation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from types import MappingProxyType
from typing import Final, Mapping

__all__ = [
    "GUIDELINES_TITLE",
    "GUIDELINES_NOTIFIED_ON",
    "GUIDELINES_ISSUING_AUTHORITY",
    "GUIDELINES_AUTHORITY",
    "GUIDELINES_ENABLING_PROVISION",
    "GUIDELINES_PARENT_PROVISION",
    "GUIDELINES_SCHEDULE",
    "GUIDELINES_PROHIBITION",
    "DPDP_ACT_TITLE",
    "DPDP_SECTION_6_COMMENCEMENT",
    "NCH_CHANNELS",
    "COMPLIANT_CLAUSE_ID",
    "COMPLIANT_CATEGORY",
    "AnnexureClause",
    "CCPAClause",
    "DpdpProvision",
    "DPDPProvision",
    "CCPA_ANNEXURE_1_CLAUSES",
    "CCPA_CLAUSES",
    "SUPPORTED_CLAUSE_IDS",
    "DPDP_SECTION_6_4",
    "DPDP_PROVISIONS",
    "ALL_LABEL_IDS",
    "InvalidClauseError",
    "validate_clause_id",
    "get_clause",
    "get_clause_by_slug",
    "canonical_category",
    "canonical_ccpa_citation",
    "ccpa_citation",
    "dpdp_citation",
    "find_forbidden_references",
]

GUIDELINES_TITLE: Final[str] = "Guidelines for Prevention and Regulation of Dark Patterns, 2023"
GUIDELINES_NOTIFIED_ON: Final[date] = date(2023, 11, 30)
GUIDELINES_ISSUING_AUTHORITY: Final[str] = "Central Consumer Protection Authority (CCPA)"
GUIDELINES_AUTHORITY: Final[str] = GUIDELINES_ISSUING_AUTHORITY
GUIDELINES_ENABLING_PROVISION: Final[str] = "Section 18, Consumer Protection Act, 2019"
GUIDELINES_PARENT_PROVISION: Final[str] = "section 18 of the Consumer Protection Act, 2019 (35 of 2019)"
GUIDELINES_SCHEDULE: Final[str] = "Annexure 1 (Specified Dark Patterns)"
GUIDELINES_PROHIBITION: Final[str] = "Guideline 4"

DPDP_ACT_TITLE: Final[str] = "Digital Personal Data Protection Act, 2023 (22 of 2023)"
DPDP_SECTION_6_COMMENCEMENT: Final[date] = date(2027, 5, 13)

NCH_CHANNELS: Final[Mapping[str, str]] = MappingProxyType({
    "name": "National Consumer Helpline (NCH)",
    "toll_free": "1915",
    "toll_free_alt": "1800-11-4000",
    "whatsapp_sms": "+91 88000 01915",
    "portal": "https://consumerhelpline.gov.in",
    "email": "nch-ca@gov.in",
})

#: Label used for flows that exhibit none of the eight in-scope patterns.
COMPLIANT_CLAUSE_ID: Final[int] = 0
COMPLIANT_CATEGORY: Final[str] = "Compliant"


@dataclass(frozen=True, slots=True)
class AnnexureClause:
    """One specified dark pattern from Annexure 1 of the 2023 Guidelines."""

    clause_id: int
    slug: str
    name: str
    official_citation: str
    statutory_definition: str
    dpdp_section_6_4_relevant: bool
    title_hi: str = ""
    default_severity: str = "medium"

    @property
    def title(self) -> str:
        return self.name

    @property
    def definition(self) -> str:
        return self.statutory_definition

    @property
    def citation(self) -> str:
        return self.official_citation

    @property
    def short_citation(self) -> str:
        return f"CCPA Dark Patterns Guidelines 2023, Annexure 1, Clause {self.clause_id} ({self.name})"


CCPAClause = AnnexureClause


@dataclass(frozen=True, slots=True)
class DpdpProvision:
    """A provision of the Digital Personal Data Protection Act, 2023."""

    act: str
    section: str
    official_citation: str
    statutory_definition: str
    commencement_date: date
    commencement_note: str
    title: str = "Right to withdraw consent with comparable ease"

    @property
    def text(self) -> str:
        return self.statutory_definition

    @property
    def citation(self) -> str:
        return self.official_citation

    def is_in_force(self, on: date) -> bool:
        """Return True when the provision is operative on the given date."""
        return on >= self.commencement_date

    def status_note(self, on: date | None = None) -> str:
        today = on or date.today()
        when = self.commencement_date.strftime("%d %B %Y")
        if today < self.commencement_date:
            return (
                f"Section {self.section} commences on {when} under the DPDP Rules, 2025 phased "
                "commencement; cited as the applicable statutory standard, not yet enforceable."
            )
        return f"Section {self.section} in force since {when} (DPDP Rules, 2025)."


DPDPProvision = DpdpProvision


def _citation(clause_id: int, name: str) -> str:
    return f"{GUIDELINES_TITLE} — Annexure 1, Clause {clause_id} ({name})"


_CLAUSES: Final[tuple[AnnexureClause, ...]] = (
    AnnexureClause(
        clause_id=1,
        slug="false_urgency",
        name="False Urgency",
        official_citation=_citation(1, "False Urgency"),
        statutory_definition=(
            "Falsely stating or implying a sense of urgency or scarcity so as to mislead a "
            "user into making an immediate purchase or taking an immediate action, for "
            "example by showing false popularity of a product or service, or by "
            "representing that quantities are more limited than they actually are."
        ),
        dpdp_section_6_4_relevant=False,
        title_hi="झूठी तात्कालिकता",
        default_severity="medium",
    ),
    AnnexureClause(
        clause_id=2,
        slug="basket_sneaking",
        name="Basket Sneaking",
        official_citation=_citation(2, "Basket Sneaking"),
        statutory_definition=(
            "Including additional items such as products, services, or payments to charity "
            "or donation at checkout without the user's consent, so that the total payable "
            "exceeds the amount for the product or service the user chose. Free samples, "
            "complimentary services, and necessary fees disclosed at the time of purchase "
            "are excluded."
        ),
        dpdp_section_6_4_relevant=False,
        title_hi="बास्केट स्नीकिंग",
        default_severity="high",
    ),
    AnnexureClause(
        clause_id=3,
        slug="confirm_shaming",
        name="Confirm Shaming",
        official_citation=_citation(3, "Confirm Shaming"),
        statutory_definition=(
            "Using a phrase, video, audio or any other means to create a sense of fear, "
            "shame, ridicule or guilt in the user's mind so as to nudge the user to act in a "
            "certain way, resulting in the user purchasing a product or service or "
            "continuing a subscription."
        ),
        dpdp_section_6_4_relevant=True,
        title_hi="कन्फ़र्म शेमिंग",
        default_severity="medium",
    ),
    AnnexureClause(
        clause_id=4,
        slug="forced_action",
        name="Forced Action",
        official_citation=_citation(4, "Forced Action"),
        statutory_definition=(
            "Forcing a user into an action that requires buying additional goods, "
            "subscribing or signing up for an unrelated service, downloading an unintended "
            "separate app, or sharing personal information, in order to buy or subscribe to "
            "the product or service the user originally intended."
        ),
        dpdp_section_6_4_relevant=True,
        title_hi="जबरन कार्रवाई",
        default_severity="high",
    ),
    AnnexureClause(
        clause_id=5,
        slug="subscription_trap",
        name="Subscription Trap",
        official_citation=_citation(5, "Subscription Trap"),
        statutory_definition=(
            "Making cancellation of a paid subscription impossible or a complex and lengthy "
            "process; hiding the cancellation option; forcing a user to provide payment "
            "details or auto-debit authorisation to avail a free subscription; or making "
            "cancellation instructions ambiguous, latent, confusing or cumbersome."
        ),
        dpdp_section_6_4_relevant=True,
        title_hi="सब्सक्रिप्शन ट्रैप",
        default_severity="high",
    ),
    AnnexureClause(
        clause_id=6,
        slug="interface_interference",
        name="Interface Interference",
        official_citation=_citation(6, "Interface Interference"),
        statutory_definition=(
            "A design element that manipulates the user interface by highlighting certain "
            "information and obscuring other relevant information, so as to misdirect a "
            "user from taking an action they desire."
        ),
        dpdp_section_6_4_relevant=True,
        title_hi="इंटरफ़ेस में हस्तक्षेप",
        default_severity="medium",
    ),
    AnnexureClause(
        clause_id=7,
        slug="bait_and_switch",
        name="Bait and Switch",
        official_citation=_citation(7, "Bait and Switch"),
        statutory_definition=(
            "Advertising a particular outcome based on the user's action but deceptively "
            "serving an alternate outcome, for example offering a low-priced product that "
            "turns out to be unavailable and substituting a higher-priced one."
        ),
        dpdp_section_6_4_relevant=False,
        title_hi="बेट एंड स्विच",
        default_severity="high",
    ),
    AnnexureClause(
        clause_id=8,
        slug="drip_pricing",
        name="Drip Pricing",
        official_citation=_citation(8, "Drip Pricing"),
        statutory_definition=(
            "Not revealing elements of the price upfront or revealing them surreptitiously "
            "within the user experience; revealing a higher price after purchase "
            "confirmation; advertising a product as free without disclosing that continued "
            "use needs in-app purchases; or withholding a paid-for service unless something "
            "more is bought."
        ),
        dpdp_section_6_4_relevant=False,
        title_hi="ड्रिप प्राइसिंग",
        default_severity="high",
    ),
)

#: Canonical, read-only mapping of clause ID (1-8) to its Annexure 1 entry.
CCPA_ANNEXURE_1_CLAUSES: Final[Mapping[int, AnnexureClause]] = MappingProxyType(
    {clause.clause_id: clause for clause in _CLAUSES}
)
CCPA_CLAUSES: Final[Mapping[int, AnnexureClause]] = CCPA_ANNEXURE_1_CLAUSES
SUPPORTED_CLAUSE_IDS: Final[tuple[int, ...]] = tuple(CCPA_ANNEXURE_1_CLAUSES.keys())

_BY_SLUG: Final[Mapping[str, AnnexureClause]] = MappingProxyType(
    {clause.slug: clause for clause in _CLAUSES}
)

#: Every label the classifier may emit: 0 (Compliant) followed by clauses 1-8.
ALL_LABEL_IDS: Final[tuple[int, ...]] = (COMPLIANT_CLAUSE_ID, *CCPA_ANNEXURE_1_CLAUSES.keys())

DPDP_SECTION_6_4: Final[DpdpProvision] = DpdpProvision(
    act="Digital Personal Data Protection Act, 2023",
    section="6(4)",
    official_citation="DPDP Act, 2023 — Section 6(4)",
    statutory_definition=(
        "Where consent given by the Data Principal is the basis of processing of personal "
        "data, the Data Principal may withdraw that consent at any time, and withdrawing "
        "it must be comparably easy to giving it."
    ),
    commencement_date=DPDP_SECTION_6_COMMENCEMENT,
    commencement_note=(
        "Brought into force eighteen months after publication of MeitY's November 2025 "
        "enforcement notification (sub-sections (1) to (8) of Section 6). Verify the exact "
        "date against the Gazette before relying on it in a filing."
    ),
)

DPDP_PROVISIONS: Final[Mapping[str, DpdpProvision]] = MappingProxyType({"6(4)": DPDP_SECTION_6_4})


class InvalidClauseError(ValueError):
    """Raised when a clause identifier or slug is not in the canonical set."""


def validate_clause_id(clause_id: object, *, allow_compliant: bool = True) -> int:
    """Return ``clause_id`` as an ``int`` if it is a valid label, else raise.

    Valid labels are 1-8 (Annexure 1 clauses) and, when ``allow_compliant`` is
    True, 0 (Compliant). Booleans and non-integers are rejected outright.
    """
    if isinstance(clause_id, bool) or not isinstance(clause_id, int):
        raise InvalidClauseError(f"clause_id must be an int, got {type(clause_id).__name__}")
    if clause_id == COMPLIANT_CLAUSE_ID:
        if allow_compliant:
            return clause_id
        raise InvalidClauseError("clause_id 0 (Compliant) is not allowed here")
    if clause_id not in CCPA_ANNEXURE_1_CLAUSES:
        raise InvalidClauseError(
            f"clause_id {clause_id} is outside the in-scope Annexure 1 clauses 1-8"
        )
    return clause_id


def get_clause(clause_id: int) -> AnnexureClause:
    validated = validate_clause_id(clause_id, allow_compliant=False)
    return CCPA_ANNEXURE_1_CLAUSES[validated]


def get_clause_by_slug(slug: str) -> AnnexureClause:
    """Look up an Annexure 1 clause by its slug (e.g. ``"drip_pricing"``)."""
    normalised = slug.strip().lower().replace("-", "_").replace(" ", "_")
    try:
        return _BY_SLUG[normalised]
    except KeyError as exc:
        raise InvalidClauseError(
            f"unknown clause slug {slug!r}; expected one of {sorted(_BY_SLUG)}"
        ) from exc


def canonical_category(clause_id: int) -> str:
    """Category name for a label: the clause name, or ``"Compliant"`` for 0."""
    validated = validate_clause_id(clause_id)
    if validated == COMPLIANT_CLAUSE_ID:
        return COMPLIANT_CATEGORY
    return CCPA_ANNEXURE_1_CLAUSES[validated].name


def canonical_ccpa_citation(clause_id: int) -> str | None:
    """Official Annexure 1 citation for a label, or ``None`` for Compliant."""
    validated = validate_clause_id(clause_id)
    if validated == COMPLIANT_CLAUSE_ID:
        return None
    return CCPA_ANNEXURE_1_CLAUSES[validated].official_citation


def ccpa_citation(clause_id: int) -> str:
    return get_clause(clause_id).official_citation


def dpdp_citation(section: str = "6(4)", on: date | None = None) -> str:
    """Return the canonical DPDP Section 6(4) citation."""
    if section != "6(4)":
        raise InvalidClauseError(f"unsupported DPDP section {section!r}; only '6(4)' is in scope")
    return DPDP_SECTION_6_4.official_citation


_FORBIDDEN_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("GDPR", re.compile(r"\bGDPR\b", re.IGNORECASE)),
    ("GDPR", re.compile(r"General\s+Data\s+Protection\s+Regulation", re.IGNORECASE)),
    ("US FTC", re.compile(r"\bFTC\b")),
    ("US FTC", re.compile(r"Federal\s+Trade\s+Commission", re.IGNORECASE)),
    ("DPDP Section 6(7)", re.compile(r"(?:Section|Sec\.?|S\.|§)\s*6\s*\(\s*7\s*\)", re.IGNORECASE)),
    ("DPDP Section 6(7)", re.compile(r"(?<![\w(])6\s*\(\s*7\s*\)")),
)


def find_forbidden_references(text: str) -> list[str]:
    """Return the labels of any out-of-scope legal references found in ``text``."""
    hits: list[str] = []
    for label, pattern in _FORBIDDEN_PATTERNS:
        if pattern.search(text) and label not in hits:
            hits.append(label)
    return hits
