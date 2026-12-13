"""Shared statutory constants for Consent-Forensics (DarkPattern-Court)."""

from shared.ccpa_clauses import (
    CCPA_ANNEXURE_1_CLAUSES,
    COMPLIANT_CATEGORY,
    COMPLIANT_CLAUSE_ID,
    DPDP_SECTION_6_4,
    AnnexureClause,
    DpdpProvision,
    InvalidClauseError,
    canonical_category,
    canonical_ccpa_citation,
    find_forbidden_references,
    get_clause_by_slug,
    validate_clause_id,
)

__all__ = [
    "CCPA_ANNEXURE_1_CLAUSES",
    "COMPLIANT_CATEGORY",
    "COMPLIANT_CLAUSE_ID",
    "DPDP_SECTION_6_4",
    "AnnexureClause",
    "DpdpProvision",
    "InvalidClauseError",
    "canonical_category",
    "canonical_ccpa_citation",
    "find_forbidden_references",
    "get_clause_by_slug",
    "validate_clause_id",
]
