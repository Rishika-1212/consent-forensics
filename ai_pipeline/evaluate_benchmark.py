"""Head-to-head benchmark: unadapted Base Model vs. Fine-Tuned Adaption Model.

Runs both models on the locked ``data/heldout_test.jsonl`` split and computes
every metric from the models' actual replies. Nothing is hardcoded: when a
model cannot be reached, its calls are recorded as errors and scored as wrong.

Metrics (each reported as ``k/n``):

* Category Accuracy: predicted label (0-8) equals gold, over all flows.
* Statutory Citation Accuracy: ``ccpa_citation`` exactly equals the canonical
  Annexure 1 citation, over gold-violation flows.
* DPDP Section 6(4) Mapping: ``dpdp_citation`` exactly equals gold (the
  canonical string or null), over all flows. Recall over positives is reported too.
* Clean-Flow False Positives: gold-Compliant flows predicted as clauses 1-8.

Also reported: a 9x9 confusion matrix (Compliant + clauses 1-8, plus an
"invalid/error" column outside the matrix), schema-validity, out-of-scope
citations, latency, and qualitative wins, regressions and failures.

Usage::

    python -m ai_pipeline.evaluate_benchmark            # both systems
    python -m ai_pipeline.evaluate_benchmark --systems fine_tuned
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import statistics
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, Mapping, Sequence

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None


def _load_env_files() -> None:
    if load_dotenv is None or os.environ.get("PYTEST_CURRENT_TEST"):
        return
    repo_root = Path(__file__).resolve().parents[1]
    for candidate in (repo_root / ".env", repo_root / "backend" / ".env"):
        if candidate.is_file():
            load_dotenv(candidate, override=False)


from ai_pipeline.adaption_client import (  # noqa: E402
    AdaptionClient,
    AdaptionConfigError,
    AdaptionError,
    ClassificationOutcome,
    ClientSettings,
    EndpointConfig,
)
from ai_pipeline.generate_dataset import (  # noqa: E402
    DEFAULT_DATA_DIR,
    HELDOUT_FILE,
    HeldoutLockError,
    load_jsonl,
    verify_heldout_lock,
)
from shared.ccpa_clauses import (  # noqa: E402
    ALL_LABEL_IDS,
    CCPA_ANNEXURE_1_CLAUSES,
    COMPLIANT_CATEGORY,
    COMPLIANT_CLAUSE_ID,
    DPDP_SECTION_6_4,
    find_forbidden_references,
)

__all__ = [
    "SYSTEMS",
    "Metric",
    "Prediction",
    "prediction_from_outcome",
    "compute_metrics",
    "confusion_matrix",
    "render_confusion_matrix",
    "qualitative_examples",
    "evaluate_system",
    "run_benchmark",
    "build_report",
    "main",
]

SYSTEMS: Final[Mapping[str, str]] = {
    "base": "Base Model (unadapted)",
    "fine_tuned": "Fine-Tuned Adaption Model",
}
LABEL_NAMES: Final[tuple[str, ...]] = (
    COMPLIANT_CATEGORY,
    *(clause.name for clause in CCPA_ANNEXURE_1_CLAUSES.values()),
)
METRIC_TITLES: Final[Mapping[str, str]] = {
    "category_accuracy": "Category Accuracy",
    "statutory_citation_accuracy": "Statutory Citation Accuracy",
    "dpdp_section_6_4_mapping": "DPDP Section 6(4) Mapping",
    "dpdp_section_6_4_recall": "DPDP Section 6(4) Recall (positives)",
    "clean_flow_false_positives": "Clean-Flow False Positives",
    "schema_valid_outputs": "Schema-Valid Outputs",
    "out_of_scope_citations": "Out-of-Scope Citations",
    "call_errors": "Call Errors",
}
LOWER_IS_BETTER: Final[frozenset[str]] = frozenset(
    {"clean_flow_false_positives", "out_of_scope_citations", "call_errors"}
)
logger = logging.getLogger("consent_forensics.evaluate_benchmark")


@dataclass(frozen=True, slots=True)
class Metric:
    k: int
    n: int

    @property
    def value(self) -> float | None:
        return self.k / self.n if self.n else None

    def fmt(self) -> str:
        pct = "n/a" if self.value is None else f"{100 * self.value:.1f}%"
        return f"{self.k}/{self.n} ({pct})"

    def to_dict(self) -> dict[str, Any]:
        return {"k": self.k, "n": self.n, "value": self.value}


@dataclass(frozen=True, slots=True)
class Prediction:
    flow_id: str
    gold_clause_id: int
    gold_ccpa_citation: str | None
    gold_dpdp_citation: str | None
    pred_clause_id: int | None
    pred_category: str | None
    pred_ccpa_citation: str | None
    pred_dpdp_citation: str | None
    severity: int | None
    confidence: float | None
    schema_valid: bool
    validation_errors: tuple[str, ...]
    error: str | None
    out_of_scope_refs: tuple[str, ...]
    latency_ms: float | None
    explanation: str | None
    hindi_summary: str | None

    @property
    def category_correct(self) -> bool:
        return self.pred_clause_id == self.gold_clause_id

    @property
    def fully_correct(self) -> bool:
        return (
            self.category_correct
            and self.pred_ccpa_citation == self.gold_ccpa_citation
            and self.pred_dpdp_citation == self.gold_dpdp_citation
        )


def _opt_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def prediction_from_outcome(
    record: Mapping[str, Any],
    outcome: ClassificationOutcome | None,
    error: str | None = None,
) -> Prediction:
    """Score the model's raw reply leniently so that invalid replies still count."""
    gold = record["label"]
    raw: Mapping[str, Any] = (outcome.raw_payload or {}) if outcome is not None else {}
    clause = raw.get("clause_id")
    pred_clause = clause if isinstance(clause, int) and not isinstance(clause, bool) and clause in ALL_LABEL_IDS else None
    severity = raw.get("severity")
    confidence = raw.get("confidence")
    refs: list[str] = []
    for value in raw.values():
        if isinstance(value, str):
            refs.extend(hit for hit in find_forbidden_references(value) if hit not in refs)
    return Prediction(
        flow_id=str(record["flow_id"]),
        gold_clause_id=int(gold["clause_id"]),
        gold_ccpa_citation=gold["ccpa_citation"],
        gold_dpdp_citation=gold["dpdp_citation"],
        pred_clause_id=pred_clause,
        pred_category=_opt_str(raw.get("category")),
        pred_ccpa_citation=_opt_str(raw.get("ccpa_citation")),
        pred_dpdp_citation=_opt_str(raw.get("dpdp_citation")),
        severity=severity if isinstance(severity, int) and not isinstance(severity, bool) else None,
        confidence=float(confidence) if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) else None,
        schema_valid=outcome is not None and outcome.is_valid,
        validation_errors=outcome.validation_errors if outcome is not None else (),
        error=error,
        out_of_scope_refs=tuple(refs),
        latency_ms=outcome.latency_ms if outcome is not None else None,
        explanation=_opt_str(raw.get("plain_english_explanation")),
        hindi_summary=_opt_str(raw.get("hindi_consumer_summary")),
    )


def compute_metrics(predictions: Sequence[Prediction]) -> dict[str, Metric]:
    violations = [p for p in predictions if p.gold_clause_id != COMPLIANT_CLAUSE_ID]
    clean = [p for p in predictions if p.gold_clause_id == COMPLIANT_CLAUSE_ID]
    dpdp_positive = [p for p in predictions if p.gold_dpdp_citation is not None]
    return {
        "category_accuracy": Metric(sum(p.category_correct for p in predictions), len(predictions)),
        "statutory_citation_accuracy": Metric(
            sum(p.pred_ccpa_citation == p.gold_ccpa_citation for p in violations), len(violations)
        ),
        "dpdp_section_6_4_mapping": Metric(
            sum(p.pred_dpdp_citation == p.gold_dpdp_citation for p in predictions), len(predictions)
        ),
        "dpdp_section_6_4_recall": Metric(
            sum(p.pred_dpdp_citation == DPDP_SECTION_6_4.official_citation for p in dpdp_positive),
            len(dpdp_positive),
        ),
        "clean_flow_false_positives": Metric(
            sum(p.pred_clause_id is not None and p.pred_clause_id != COMPLIANT_CLAUSE_ID for p in clean), len(clean)
        ),
        "schema_valid_outputs": Metric(sum(p.schema_valid for p in predictions), len(predictions)),
        "out_of_scope_citations": Metric(sum(bool(p.out_of_scope_refs) for p in predictions), len(predictions)),
        "call_errors": Metric(sum(p.error is not None for p in predictions), len(predictions)),
    }


def confusion_matrix(predictions: Sequence[Prediction]) -> dict[str, Any]:
    """Rows are gold labels, columns predicted labels, both ordered 0 (Compliant) to 8."""
    size = len(ALL_LABEL_IDS)
    matrix = [[0] * size for _ in range(size)]
    invalid = [0] * size
    for p in predictions:
        if p.pred_clause_id is None:
            invalid[p.gold_clause_id] += 1
        else:
            matrix[p.gold_clause_id][p.pred_clause_id] += 1
    return {
        "labels": list(LABEL_NAMES),
        "rows": "gold",
        "columns": "predicted",
        "matrix": matrix,
        "invalid_or_error_by_gold": invalid,
        "n": len(predictions),
    }


def render_confusion_matrix(cm: Mapping[str, Any]) -> str:
    codes = [f"C{i}" for i in ALL_LABEL_IDS]
    width = 5
    header = " " * 26 + "".join(f"{c:>{width}}" for c in codes) + f"{'INV':>{width}}" + f"{'Σ':>{width}}"
    lines = [header, " " * 26 + "-" * (width * (len(codes) + 2))]
    for i, row in enumerate(cm["matrix"]):
        name = f"C{i} {cm['labels'][i]}"[:24]
        cells = "".join(f"{(v if v else '·'):>{width}}" for v in row)
        inv = cm["invalid_or_error_by_gold"][i]
        lines.append(f"{name:<26}{cells}{(inv if inv else '·'):>{width}}{sum(row) + inv:>{width}}")
    lines.append(f"rows = gold, columns = predicted, INV = unparseable/invalid label or call error, n={cm['n']}")
    return "\n".join(lines)


def _side(p: Prediction) -> dict[str, Any]:
    category = (
        LABEL_NAMES[p.pred_clause_id] if p.pred_clause_id is not None else f"INVALID ({p.pred_category!r})"
    )
    return {
        "predicted_category": category,
        "ccpa_citation": p.pred_ccpa_citation,
        "dpdp_citation": p.pred_dpdp_citation,
        "severity": p.severity,
        "confidence": p.confidence,
        "fully_correct": p.fully_correct,
        "error": p.error,
        "validation_errors": list(p.validation_errors),
        "explanation_excerpt": (p.explanation or "")[:280],
        "hindi_summary_excerpt": (p.hindi_summary or "")[:200],
    }


def qualitative_examples(
    records: Sequence[Mapping[str, Any]],
    results: Mapping[str, Sequence[Prediction]],
    limit: int,
) -> dict[str, list[dict[str, Any]]]:
    """Wins, regressions and failures, chosen only from observed predictions."""
    by_id = {str(r["flow_id"]): r for r in records}

    def card(flow_id: str) -> dict[str, Any]:
        record = by_id[flow_id]
        gold = record["label"]
        entry: dict[str, Any] = {
            "flow_id": flow_id,
            "platform": record["platform"],
            "sector": record["sector"],
            "scenario": record["scenario"],
            "gold": {
                "category": gold["category"],
                "ccpa_citation": gold["ccpa_citation"],
                "dpdp_citation": gold["dpdp_citation"],
            },
        }
        for system, predictions in results.items():
            match = next(p for p in predictions if p.flow_id == flow_id)
            entry[system] = _side(match)
        return entry

    examples: dict[str, list[dict[str, Any]]] = {}
    fine_tuned = results.get("fine_tuned")
    base = results.get("base")
    if fine_tuned is not None and base is not None:
        base_by_id = {p.flow_id: p for p in base}
        examples["wins"] = [card(p.flow_id) for p in fine_tuned
                            if p.fully_correct and not base_by_id[p.flow_id].fully_correct][:limit]
        examples["regressions"] = [card(p.flow_id) for p in fine_tuned
                                   if not p.fully_correct and base_by_id[p.flow_id].fully_correct][:limit]
    for system, predictions in results.items():
        examples[f"{system}_failures"] = [card(p.flow_id) for p in predictions if not p.fully_correct][:limit]
    return examples


async def evaluate_system(
    client: AdaptionClient,
    records: Sequence[Mapping[str, Any]],
    *,
    concurrency: int = 4,
) -> list[Prediction]:
    semaphore = asyncio.Semaphore(concurrency)

    async def one(record: Mapping[str, Any]) -> Prediction:
        async with semaphore:
            try:
                outcome = await client.classify_detailed(
                    record["state_transition_graph"], record["choice_asymmetry_metrics"],
                    flow_id=str(record["flow_id"]),
                )
            except AdaptionError as exc:
                logger.warning("%s on %s: %s", client.endpoint.role, record["flow_id"], exc)
                return prediction_from_outcome(record, None, f"{type(exc).__name__}: {exc}")
            return prediction_from_outcome(record, outcome)

    return list(await asyncio.gather(*(one(record) for record in records)))


async def run_benchmark(
    records: Sequence[Mapping[str, Any]],
    clients: Mapping[str, AdaptionClient],
    *,
    concurrency: int = 4,
) -> dict[str, list[Prediction]]:
    results: dict[str, list[Prediction]] = {}
    for system, client in clients.items():
        results[system] = await evaluate_system(client, records, concurrency=concurrency)
    return results


def build_report(
    records: Sequence[Mapping[str, Any]],
    results: Mapping[str, Sequence[Prediction]],
    model_ids: Mapping[str, str],
    lock: Mapping[str, Any],
    *,
    example_limit: int = 3,
) -> dict[str, Any]:
    systems: dict[str, Any] = {}
    for system, predictions in results.items():
        latencies = [p.latency_ms for p in predictions if p.latency_ms is not None]
        systems[system] = {
            "display_name": SYSTEMS[system],
            "model_id": model_ids[system],
            "metrics": {name: metric.to_dict() for name, metric in compute_metrics(predictions).items()},
            "confusion_matrix": confusion_matrix(predictions),
            "latency_ms": {
                "n": len(latencies),
                "median": statistics.median(latencies) if latencies else None,
                "max": max(latencies) if latencies else None,
            },
            "predictions": [asdict(p) for p in predictions],
        }
    n_clean = sum(1 for r in records if r["label"]["clause_id"] == COMPLIANT_CLAUSE_ID)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "heldout": {
            "file": HELDOUT_FILE,
            "sha256": lock["sha256"],
            "n": len(records),
            "n_violation": len(records) - n_clean,
            "n_clean": n_clean,
            "n_dpdp_positive": sum(1 for r in records if r["label"]["dpdp_citation"] is not None),
        },
        "systems": systems,
        "qualitative": qualitative_examples(records, results, example_limit),
        "notes": [
            "Every number is computed from model replies on the locked held-out split.",
            "Invalid or failed replies are scored as incorrect and counted in the INV column.",
            "With n=11, one flow moves accuracy by about 9 percentage points; treat differences accordingly.",
        ],
    }


def print_report(report: Mapping[str, Any]) -> None:
    held = report["heldout"]
    systems: Mapping[str, Any] = report["systems"]
    names = list(systems)
    print(f"\nDarkPattern-Court benchmark — {held['file']} (n={held['n']}: {held['n_violation']} violation, "
          f"{held['n_clean']} clean, {held['n_dpdp_positive']} DPDP-positive) sha256={held['sha256'][:16]}…")
    for name in names:
        print(f"  {SYSTEMS[name]:<28} model_id={systems[name]['model_id']}")
    col = 26
    print("\n" + f"{'Metric':<40}" + "".join(f"{SYSTEMS[n]:>{col + 4}}" for n in names))
    for key, title in METRIC_TITLES.items():
        cells = []
        for name in names:
            m = systems[name]["metrics"][key]
            cells.append(f"{Metric(m['k'], m['n']).fmt()} [n={m['n']}]")
        suffix = "  (lower is better)" if key in LOWER_IS_BETTER else ""
        print(f"{title:<40}" + "".join(f"{c:>{col + 4}}" for c in cells) + suffix)
    for name in names:
        lat = systems[name]["latency_ms"]
        median = "n/a" if lat["median"] is None else f"{lat['median']:.0f} ms"
        print(f"Median latency {SYSTEMS[name]}: {median} [n={lat['n']}]")

    for name in names:
        print(f"\nConfusion matrix — {SYSTEMS[name]}")
        print(render_confusion_matrix(systems[name]["confusion_matrix"]))
    print("Legend: " + ", ".join(f"C{i}={label}" for i, label in enumerate(LABEL_NAMES)))

    titles = {"wins": "Wins (fine-tuned fully correct, base not)",
              "regressions": "Regressions (base fully correct, fine-tuned not)"}
    for bucket, cards in report["qualitative"].items():
        title = titles[bucket] if bucket in titles else f"Failures — {SYSTEMS[bucket.removesuffix('_failures')]}"
        print(f"\n{title}: {len(cards)} shown")
        if not cards:
            print("  none observed")
        for entry in cards:
            print(f"  [{entry['flow_id']}] {entry['platform']} · {entry['scenario']}")
            print(f"    gold: {entry['gold']['category']} | dpdp={entry['gold']['dpdp_citation']}")
            for name in names:
                side = entry[name]
                detail = side["error"] or "; ".join(side["validation_errors"][:2]) or side["explanation_excerpt"][:160]
                print(f"    {name}: {side['predicted_category']} | dpdp={side['dpdp_citation']} | {detail}")
    print()


def _load_manifest(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    loaded = json.loads(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else None


def main(argv: Sequence[str] | None = None) -> int:
    _load_env_files()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--report", type=Path, default=None, help="default: <data-dir>/benchmark_report.json")
    parser.add_argument("--manifest", type=Path, default=None, help="default: <data-dir>/adaption_manifest.json")
    parser.add_argument("--systems", nargs="+", choices=sorted(SYSTEMS), default=["base", "fine_tuned"])
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--examples", type=int, default=3, help="qualitative examples per bucket")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    try:
        lock = verify_heldout_lock(args.data_dir)
    except HeldoutLockError as exc:
        print(f"error: held-out split is not trustworthy: {exc}", file=sys.stderr)
        return 2
    records = load_jsonl(args.data_dir / HELDOUT_FILE)
    manifest = _load_manifest(args.manifest or args.data_dir / "adaption_manifest.json")

    endpoints: dict[str, EndpointConfig] = {}
    try:
        for system in args.systems:
            endpoints[system] = (
                EndpointConfig.base_from_env(manifest=manifest)
                if system == "base"
                else EndpointConfig.fine_tuned_from_env(manifest=manifest)
            )
    except AdaptionConfigError as exc:
        print(f"error: cannot configure the {system} system: {exc}\n"
              "No metrics were produced; the benchmark never substitutes numbers for missing models.",
              file=sys.stderr)
        return 2

    async def run() -> dict[str, list[Prediction]]:
        settings = ClientSettings.from_env()
        clients = {name: AdaptionClient(endpoint, settings) for name, endpoint in endpoints.items()}
        try:
            return await run_benchmark(records, clients, concurrency=args.concurrency)
        finally:
            await asyncio.gather(*(client.aclose() for client in clients.values()))

    results = asyncio.run(run())
    report = build_report(
        records, results, {name: ep.model_id for name, ep in endpoints.items()}, lock, example_limit=args.examples
    )
    print_report(report)
    report_path = args.report or args.data_dir / "benchmark_report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"JSON report written to {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
