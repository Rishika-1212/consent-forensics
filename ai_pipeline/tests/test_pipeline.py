"""Test suite for the Consent-Forensics AI & statutory inference pipeline.

Run from the repository root::

    python -m pytest ai_pipeline/tests -q
"""

from __future__ import annotations

import asyncio
import json
import shutil
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest

from ai_pipeline import evaluate_benchmark as bench
from ai_pipeline import generate_dataset as gen
from ai_pipeline import train_adaption as train
from ai_pipeline.adaption_client import (
    DEFAULT_ADAPTION_BASE_URL,
    AdaptionAPIError,
    AdaptionClient,
    AdaptionConfigError,
    AdaptionTimeoutError,
    AdaptionTransportError,
    ClientSettings,
    EndpointConfig,
    InvalidInputError,
    ResponseParseError,
    ResponseValidationError,
    ViolationClassification,
    extract_json_object,
    normalize_adaption_base_url,
    validate_classification_payload,
)
from shared.ccpa_clauses import (
    CCPA_ANNEXURE_1_CLAUSES,
    COMPLIANT_CLAUSE_ID,
    DPDP_SECTION_6_4,
    GUIDELINES_NOTIFIED_ON,
    InvalidClauseError,
    canonical_ccpa_citation,
    find_forbidden_references,
    get_clause_by_slug,
    validate_clause_id,
)

FAST = ClientSettings(max_attempts=3, backoff_initial_s=0.001, backoff_max_s=0.002, backoff_jitter_s=0.0)
EXPECTED_ORDER = [
    "False Urgency", "Basket Sneaking", "Confirm Shaming", "Forced Action",
    "Subscription Trap", "Interface Interference", "Bait and Switch", "Drip Pricing",
]

Handler = Callable[[httpx.Request], httpx.Response]


# --------------------------------------------------------------------------- fixtures


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("data")
    gen.write_dataset(directory)
    return directory


@pytest.fixture()
def scratch_dir(data_dir: Path, tmp_path: Path) -> Path:
    target = tmp_path / "data"
    shutil.copytree(data_dir, target)
    return target


@pytest.fixture(scope="session")
def heldout(data_dir: Path) -> list[dict[str, Any]]:
    return gen.load_jsonl(data_dir / gen.HELDOUT_FILE)


@pytest.fixture(scope="session")
def gold_sample(heldout: list[dict[str, Any]]) -> dict[str, Any]:
    return next(r for r in heldout if r["label"]["dpdp_citation"] is not None)


def _endpoint(role: str = "fine_tuned") -> EndpointConfig:
    return EndpointConfig(role=role, base_url="https://adaption.test/v1", api_key="test-key",  # type: ignore[arg-type]
                          model_id=f"{role}-model")


def _chat(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content}}]})


def _client(handler: Handler, role: str = "fine_tuned", settings: ClientSettings = FAST) -> AdaptionClient:
    return AdaptionClient(_endpoint(role), settings, transport=httpx.MockTransport(handler))


def _classify(client: AdaptionClient, record: dict[str, Any]) -> ViolationClassification:
    async def go() -> ViolationClassification:
        async with client:
            return await client.classify(record["state_transition_graph"], record["choice_asymmetry_metrics"],
                                         flow_id=record["flow_id"])
    return asyncio.run(go())


def _flow_id(request: httpx.Request) -> str:
    body = json.loads(request.content)
    return str(json.loads(body["messages"][-1]["content"])["flow_id"])


# --------------------------------------------------------------------------- statutory constants


def test_exactly_eight_clauses_in_annexure_order() -> None:
    assert list(CCPA_ANNEXURE_1_CLAUSES) == list(range(1, 9))
    assert [c.name for c in CCPA_ANNEXURE_1_CLAUSES.values()] == EXPECTED_ORDER
    assert all(c.clause_id == i for i, c in CCPA_ANNEXURE_1_CLAUSES.items())


def test_citations_are_unique_and_canonical() -> None:
    citations = [c.official_citation for c in CCPA_ANNEXURE_1_CLAUSES.values()]
    assert len(set(citations)) == 8
    for clause in CCPA_ANNEXURE_1_CLAUSES.values():
        assert clause.official_citation.startswith("Guidelines for Prevention and Regulation of Dark Patterns, 2023")
        assert f"Annexure 1, Clause {clause.clause_id} ({clause.name})" in clause.official_citation
        assert len(clause.statutory_definition) > 80
    assert GUIDELINES_NOTIFIED_ON == date(2023, 11, 30)


def test_dpdp_section_6_4_constant() -> None:
    assert DPDP_SECTION_6_4.official_citation == "DPDP Act, 2023 — Section 6(4)"
    assert DPDP_SECTION_6_4.section == "6(4)"
    assert DPDP_SECTION_6_4.is_in_force(date(2027, 6, 1))
    assert not DPDP_SECTION_6_4.is_in_force(date(2026, 12, 11))
    relevant = {c.clause_id for c in CCPA_ANNEXURE_1_CLAUSES.values() if c.dpdp_section_6_4_relevant}
    assert relevant == {3, 4, 5, 6}


def test_constants_are_read_only() -> None:
    with pytest.raises(TypeError):
        CCPA_ANNEXURE_1_CLAUSES[9] = CCPA_ANNEXURE_1_CLAUSES[1]  # type: ignore[index]
    with pytest.raises(AttributeError):
        CCPA_ANNEXURE_1_CLAUSES[1].name = "Changed"  # type: ignore[misc]


@pytest.mark.parametrize("value", list(range(0, 9)))
def test_validate_clause_id_accepts_valid_labels(value: int) -> None:
    assert validate_clause_id(value) == value


@pytest.mark.parametrize("value", [9, -1, 13, True, False, "1", 1.0, None])
def test_validate_clause_id_rejects_invalid_labels(value: object) -> None:
    with pytest.raises(InvalidClauseError):
        validate_clause_id(value)


def test_validate_clause_id_can_forbid_compliant() -> None:
    with pytest.raises(InvalidClauseError):
        validate_clause_id(0, allow_compliant=False)


def test_get_clause_by_slug() -> None:
    assert get_clause_by_slug("drip_pricing").clause_id == 8
    assert get_clause_by_slug("Bait-and-Switch").clause_id == 7
    assert get_clause_by_slug(" interface interference ").clause_id == 6
    with pytest.raises(InvalidClauseError):
        get_clause_by_slug("nagging")


@pytest.mark.parametrize("text, expected", [
    ("Violates GDPR Article 7", ["GDPR"]),
    ("per the General Data Protection Regulation", ["GDPR"]),
    ("an FTC enforcement action", ["US FTC"]),
    ("Federal Trade Commission guidance", ["US FTC"]),
    ("consent manager under Section 6(7)", ["DPDP Section 6(7)"]),
    ("DPDP 6 (7) applies", ["DPDP Section 6(7)"]),
    ("DPDP Act, 2023 — Section 6(4)", []),
    ("Annexure 1, Clause 7 (Bait and Switch)", []),
])
def test_forbidden_reference_detection(text: str, expected: list[str]) -> None:
    assert find_forbidden_references(text) == expected


def test_statutory_constants_contain_no_forbidden_references() -> None:
    for clause in CCPA_ANNEXURE_1_CLAUSES.values():
        assert find_forbidden_references(clause.official_citation + clause.statutory_definition) == []
    assert find_forbidden_references(DPDP_SECTION_6_4.statutory_definition) == []


# --------------------------------------------------------------------------- corpus & split


def test_corpus_composition_and_authoring_order(data_dir: Path) -> None:
    records = gen.load_jsonl(data_dir / gen.TRAIN_FILE) + gen.load_jsonl(data_dir / gen.HELDOUT_FILE)
    assert len(records) == 56
    by_order = sorted(records, key=lambda r: r["authoring_order"])
    assert all(r["label"]["clause_id"] == COMPLIANT_CLAUSE_ID for r in by_order[:14])
    assert all(r["label"]["clause_id"] != COMPLIANT_CLAUSE_ID for r in by_order[14:])
    counts = Counter(r["label"]["clause_id"] for r in records)
    assert counts[0] == 14
    assert sum(counts[i] for i in range(1, 9)) == 42
    assert max(counts[i] for i in range(1, 9)) - min(counts[i] for i in range(1, 9)) <= 1
    assert {r["sector"] for r in records} == set(gen.SECTORS)


def test_every_record_passes_clause_validation(data_dir: Path) -> None:
    for name in (gen.TRAIN_FILE, gen.HELDOUT_FILE):
        for record in gen.load_jsonl(data_dir / name):
            validate_clause_id(record["label"]["clause_id"])
            assert gen.verify_record(record) == [], record["flow_id"]


def test_clean_controls_carry_no_violation_signals(data_dir: Path) -> None:
    records = gen.load_jsonl(data_dir / gen.TRAIN_FILE) + gen.load_jsonl(data_dir / gen.HELDOUT_FILE)
    for record in records:
        signals = gen.rule_signals(record["choice_asymmetry_metrics"])
        clause_id = record["label"]["clause_id"]
        assert signals == (set() if clause_id == 0 else {clause_id}), record["flow_id"]


def test_split_has_no_leakage_and_is_stratified(data_dir: Path) -> None:
    train_records = gen.load_jsonl(data_dir / gen.TRAIN_FILE)
    test_records = gen.load_jsonl(data_dir / gen.HELDOUT_FILE)
    train_ids = {r["flow_id"] for r in train_records}
    test_ids = {r["flow_id"] for r in test_records}
    assert train_ids.isdisjoint(test_ids)
    assert len(train_ids | test_ids) == 56
    assert len(test_records) in (11, 12)
    assert {r["label"]["clause_id"] for r in test_records} == set(range(9))
    assert all(r["split"] == "train" for r in train_records)
    assert all(r["split"] == "heldout_test" for r in test_records)


def test_split_is_deterministic(data_dir: Path, tmp_path: Path) -> None:
    lock_a = json.loads((data_dir / gen.LOCK_FILE).read_text(encoding="utf-8"))
    lock_b = gen.write_dataset(tmp_path / "again")
    assert lock_a["sha256"] == lock_b["sha256"]
    assert lock_a["flow_ids"] == lock_b["flow_ids"]


def test_lock_detects_tampered_heldout(scratch_dir: Path) -> None:
    path = scratch_dir / gen.HELDOUT_FILE
    lines = path.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0])
    record["label"]["severity"] = 9
    lines[0] = json.dumps(record, ensure_ascii=False, sort_keys=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(gen.HeldoutLockError, match="sha256"):
        gen.verify_heldout_lock(scratch_dir)


def test_lock_detects_train_leakage(scratch_dir: Path) -> None:
    leaked = (scratch_dir / gen.HELDOUT_FILE).read_text(encoding="utf-8").splitlines()[0]
    with (scratch_dir / gen.TRAIN_FILE).open("a", encoding="utf-8") as handle:
        handle.write(leaked + "\n")
    with pytest.raises(gen.HeldoutLockError, match="leakage"):
        gen.verify_heldout_lock(scratch_dir)


def test_generator_refuses_to_overwrite_a_different_lock(scratch_dir: Path) -> None:
    lock_path = scratch_dir / gen.LOCK_FILE
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    lock["sha256"] = "0" * 64
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    with pytest.raises(gen.HeldoutLockError, match="refusing"):
        gen.write_dataset(scratch_dir)
    assert gen.write_dataset(scratch_dir, force_relock=True)["n"] in (11, 12)


def test_verify_clauses_cli(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert gen.main(["--verify-clauses", "--out-dir", str(data_dir)]) == 0
    assert "56 ok, 0 failing" in capsys.readouterr().out


@pytest.mark.parametrize("mutate, fragment", [
    (lambda r: r["label"].update(ccpa_citation="Annexure 1, Clause 2"), "ccpa_citation"),
    (lambda r: r["label"].update(clause_id=11), "clause_id"),
    (lambda r: r["label"].update(plain_english_explanation=r["label"]["plain_english_explanation"] + " See GDPR."),
     "out-of-scope"),
    (lambda r: r["label"].update(hindi_consumer_summary="Consumer summary in English only."), "Devanagari"),
    (lambda r: r["choice_asymmetry_metrics"].update(opt_in_clicks=99), "metrics disagree"),
    (lambda r: r.pop("sector"), "missing keys"),
])
def test_verify_record_rejects_schema_breaches(
    heldout: list[dict[str, Any]], mutate: Callable[[dict[str, Any]], Any], fragment: str,
) -> None:
    record = json.loads(json.dumps(heldout[-1]))
    mutate(record)
    assert any(fragment in error for error in gen.verify_record(record))


def test_verify_record_rejects_inconsistent_dpdp(gold_sample: dict[str, Any]) -> None:
    record = json.loads(json.dumps(gold_sample))
    record["label"]["dpdp_citation"] = None
    assert any("dpdp_citation inconsistent" in e for e in gen.verify_record(record))


# --------------------------------------------------------------------------- client


def test_client_returns_validated_classification(gold_sample: dict[str, Any]) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _chat(json.dumps(gold_sample["label"], ensure_ascii=False))

    result = _classify(_client(handler), gold_sample)
    assert isinstance(result, ViolationClassification)
    assert result.clause_id == gold_sample["label"]["clause_id"]
    assert result.dpdp_citation == DPDP_SECTION_6_4.official_citation
    assert result.is_violation
    body = json.loads(calls[0].content)
    assert body["model"] == "fine_tuned-model"
    assert body["temperature"] == 0.0
    assert calls[0].headers["Authorization"] == "Bearer test-key"


def test_client_retries_transient_5xx(gold_sample: dict[str, Any]) -> None:
    statuses = iter([503, 429, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        status = next(statuses)
        return _chat(json.dumps(gold_sample["label"])) if status == 200 else httpx.Response(status, text="busy")

    async def go() -> int:
        async with _client(handler) as client:
            outcome = await client.classify_detailed(
                gold_sample["state_transition_graph"], gold_sample["choice_asymmetry_metrics"])
            return outcome.attempts

    assert asyncio.run(go()) == 3


def test_client_does_not_retry_client_errors(gold_sample: dict[str, Any]) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"error": "bad request"})

    with pytest.raises(AdaptionAPIError) as info:
        _classify(_client(handler), gold_sample)
    assert info.value.status_code == 400 and not info.value.retryable
    assert calls == 1


def test_client_gives_up_after_max_attempts_on_timeout(gold_sample: dict[str, Any]) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(AdaptionTimeoutError):
        _classify(_client(handler), gold_sample)
    assert calls == FAST.max_attempts


def test_client_retries_connection_errors(gold_sample: dict[str, Any]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(AdaptionTransportError):
        _classify(_client(handler), gold_sample)


@pytest.mark.parametrize("patch, fragment", [
    ({"ccpa_citation": "CCPA Guidelines, Clause 1"}, "ccpa_citation"),
    ({"category": "Sneaking"}, "category"),
    ({"dpdp_citation": "DPDP Act, 2023 — Section 6(7)"}, "dpdp_citation"),
    ({"plain_english_explanation": "This breaches the GDPR consent rules for sure."}, "out-of-scope"),
    ({"hindi_consumer_summary": "Please cancel."}, "Devanagari"),
    ({"severity": 11}, "severity"),
    ({"confidence": 1.4}, "confidence"),
    ({"extra": "field"}, "unknown fields"),
])
def test_client_rejects_contract_violations(gold_sample: dict[str, Any], patch: dict[str, Any], fragment: str) -> None:
    payload = {**gold_sample["label"], **patch}

    def handler(request: httpx.Request) -> httpx.Response:
        return _chat(json.dumps(payload, ensure_ascii=False))

    with pytest.raises(ResponseValidationError) as info:
        _classify(_client(handler), gold_sample)
    assert any(fragment in error for error in info.value.errors)
    assert info.value.payload["clause_id"] == payload["clause_id"]


def test_compliant_payload_rules() -> None:
    compliant = {
        "clause_id": 0, "category": "Compliant", "ccpa_citation": None, "dpdp_citation": None,
        "severity": 1, "confidence": 0.9,
        "plain_english_explanation": "All fees are itemised upfront and opt-out is symmetrical.",
        "hindi_consumer_summary": "यह प्रक्रिया नियमों के अनुरूप है और कोई छिपा शुल्क नहीं है।",
    }
    assert validate_classification_payload(compliant) == []
    assert validate_classification_payload({**compliant, "severity": 5})
    assert validate_classification_payload({**compliant, "dpdp_citation": DPDP_SECTION_6_4.official_citation})
    drip = {**compliant, "clause_id": 8, "category": "Drip Pricing", "ccpa_citation": canonical_ccpa_citation(8),
            "dpdp_citation": DPDP_SECTION_6_4.official_citation, "severity": 4}
    assert any("cannot carry" in e for e in validate_classification_payload(drip))


def test_client_parse_errors(gold_sample: dict[str, Any]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _chat("I think this is drip pricing.")

    with pytest.raises(ResponseParseError):
        _classify(_client(handler), gold_sample)


def test_extract_json_object_tolerates_fences() -> None:
    assert extract_json_object('```json\n{"clause_id": 2}\n```') == {"clause_id": 2}
    assert extract_json_object('Result: {"clause_id": 3} done') == {"clause_id": 3}


def test_client_rejects_malformed_graph_without_calling_api(gold_sample: dict[str, Any]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("network must not be called")

    broken = json.loads(json.dumps(gold_sample))
    broken["state_transition_graph"]["edges"].append(
        {"source": "S0", "target": "NOPE", "action": "tap", "clicks": 1})
    with pytest.raises(InvalidInputError):
        _classify(_client(handler), broken)
    with pytest.raises(InvalidInputError):
        asyncio.run(_client(handler).classify("not json", {}))


def test_json_schema_mode_sends_response_format(gold_sample: dict[str, Any]) -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return _chat(json.dumps(gold_sample["label"]))

    endpoint = EndpointConfig(role="fine_tuned", base_url="https://adaption.test/v1", api_key="k",
                              model_id="m", structured_output="json_schema")
    _classify(AdaptionClient(endpoint, FAST, transport=httpx.MockTransport(handler)), gold_sample)
    fmt = seen[0]["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["schema"]["properties"]["clause_id"]["enum"] == list(range(9))


def test_endpoint_resolution_falls_back_to_base_model() -> None:
    env = {"ADAPTION_BASE_URL": "https://adaption.test/v1", "ADAPTION_API_KEY": "k", "BASE_LLM_MODEL_ID": "base-7b"}
    resolved = EndpointConfig.resolve_from_env(env)
    assert resolved.role == "base" and resolved.model_id == "base-7b"
    tuned = EndpointConfig.resolve_from_env({**env, "ADAPTION_MODEL_ID": "ft-123"})
    assert tuned.role == "fine_tuned" and tuned.model_id == "ft-123"
    from_manifest = EndpointConfig.fine_tuned_from_env(env, {"status": "succeeded", "adaption_model_id": "ft-9"})
    assert from_manifest.model_id == "ft-9"
    with pytest.raises(AdaptionConfigError):
        EndpointConfig.fine_tuned_from_env(env, {"status": "failed", "adaption_model_id": "ft-9"})
    with pytest.raises(AdaptionConfigError):
        EndpointConfig.resolve_from_env({"ADAPTION_BASE_URL": "https://x.test", "ADAPTION_API_KEY": "k"})
    defaulted = EndpointConfig.base_from_env({"ADAPTION_API_KEY": "k", "BASE_LLM_MODEL_ID": "b"})
    assert defaulted.base_url == DEFAULT_ADAPTION_BASE_URL
    assert defaulted.chat_path == "/responses"
    assert normalize_adaption_base_url("https://api.prod.adaptionlabs.ai") == DEFAULT_ADAPTION_BASE_URL
    assert normalize_adaption_base_url("https://api.prod.adaptionlabs.ai/v1") == DEFAULT_ADAPTION_BASE_URL
    assert normalize_adaption_base_url("https://api.prod.adaptionlabs.ai/api/v1") == DEFAULT_ADAPTION_BASE_URL
    with pytest.raises(AdaptionConfigError):
        EndpointConfig.base_from_env({"BASE_LLM_MODEL_ID": "b"})


def test_client_supports_adaption_responses_api(gold_sample: dict[str, Any]) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(
            200,
            json={
                "id": "resp_1",
                "object": "response",
                "status": "completed",
                "model": "stack/darkpattern",
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": json.dumps(gold_sample["label"], ensure_ascii=False)}],
                    }
                ],
                "output_text": json.dumps(gold_sample["label"], ensure_ascii=False),
            },
        )

    endpoint = EndpointConfig.fine_tuned_from_env(
        {"ADAPTION_API_KEY": "k", "ADAPTION_MODEL_ID": "stack/darkpattern"}
    )
    assert endpoint.base_url == DEFAULT_ADAPTION_BASE_URL
    assert endpoint.chat_path == "/responses"
    client = AdaptionClient(endpoint, FAST, transport=httpx.MockTransport(handler))
    result = _classify(client, gold_sample)
    assert result.clause_id == gold_sample["label"]["clause_id"]
    path, body = seen[0]
    assert path == "/api/v1/responses"
    assert body["model"] == "stack/darkpattern"
    assert "instructions" in body and isinstance(body["input"], list)
    assert "response_format" not in body


# --------------------------------------------------------------------------- benchmark


def _oracle(records: list[dict[str, Any]]) -> Handler:
    gold = {r["flow_id"]: r["label"] for r in records}

    def handler(request: httpx.Request) -> httpx.Response:
        return _chat(json.dumps(gold[_flow_id(request)], ensure_ascii=False))
    return handler


def _always_compliant(request: httpx.Request) -> httpx.Response:
    return _chat(json.dumps({
        "clause_id": 0, "category": "Compliant", "ccpa_citation": None, "dpdp_citation": None,
        "severity": 1, "confidence": 0.6, "plain_english_explanation": "No dark pattern detected in this flow.",
        "hindi_consumer_summary": "इस प्रक्रिया में कोई डार्क पैटर्न नहीं मिला।",
    }, ensure_ascii=False))


def test_benchmark_metrics_are_computed_from_replies(heldout: list[dict[str, Any]], data_dir: Path) -> None:
    n = len(heldout)
    n_clean = sum(r["label"]["clause_id"] == 0 for r in heldout)
    n_pos = sum(r["label"]["dpdp_citation"] is not None for r in heldout)
    clients = {"base": _client(_always_compliant, "base"), "fine_tuned": _client(_oracle(heldout))}

    async def go() -> dict[str, list[bench.Prediction]]:
        try:
            return await bench.run_benchmark(heldout, clients, concurrency=3)
        finally:
            for client in clients.values():
                await client.aclose()

    results = asyncio.run(go())
    ft = bench.compute_metrics(results["fine_tuned"])
    base = bench.compute_metrics(results["base"])
    assert (ft["category_accuracy"].k, ft["category_accuracy"].n) == (n, n)
    assert ft["statutory_citation_accuracy"].k == ft["statutory_citation_accuracy"].n == n - n_clean
    assert ft["dpdp_section_6_4_recall"].k == n_pos
    assert ft["clean_flow_false_positives"].k == 0
    assert base["category_accuracy"].k == n_clean
    assert base["statutory_citation_accuracy"].k == 0
    assert base["dpdp_section_6_4_mapping"].k == n - n_pos
    assert base["clean_flow_false_positives"] == bench.Metric(0, n_clean)

    lock = gen.verify_heldout_lock(data_dir)
    report = bench.build_report(heldout, results, {"base": "b", "fine_tuned": "f"}, lock, example_limit=2)
    cm = report["systems"]["base"]["confusion_matrix"]
    assert len(cm["matrix"]) == 9 and all(len(row) == 9 for row in cm["matrix"])
    assert sum(map(sum, cm["matrix"])) == n
    assert all(row[0] == sum(row) for row in cm["matrix"])
    assert len(report["qualitative"]["wins"]) == 2
    assert report["qualitative"]["regressions"] == []
    assert report["qualitative"]["fine_tuned_failures"] == []
    json.dumps(report, ensure_ascii=False)
    assert "C8 Drip Pricing" in bench.render_confusion_matrix(cm)


def test_print_report_renders_every_section(
    heldout: list[dict[str, Any]], data_dir: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    clients = {"base": _client(_always_compliant, "base"), "fine_tuned": _client(_oracle(heldout))}

    async def go() -> dict[str, list[bench.Prediction]]:
        try:
            return await bench.run_benchmark(heldout, clients)
        finally:
            for client in clients.values():
                await client.aclose()

    report = bench.build_report(heldout, asyncio.run(go()), {"base": "b", "fine_tuned": "f"},
                                gen.verify_heldout_lock(data_dir), example_limit=1)
    bench.print_report(report)
    out = capsys.readouterr().out
    n = len(heldout)
    assert f"{n}/{n} (100.0%) [n={n}]" in out
    for heading in ("Wins (", "Regressions (", "Failures — Base Model", "Failures — Fine-Tuned", "Confusion matrix"):
        assert heading in out


def test_benchmark_scores_failed_calls_as_errors(heldout: list[dict[str, Any]]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="down")

    async def go() -> list[bench.Prediction]:
        async with _client(handler) as client:
            return await bench.evaluate_system(client, heldout)

    predictions = asyncio.run(go())
    metrics = bench.compute_metrics(predictions)
    assert metrics["call_errors"].k == len(heldout)
    assert metrics["category_accuracy"].k == 0
    assert metrics["clean_flow_false_positives"].k == 0
    cm = bench.confusion_matrix(predictions)
    assert sum(cm["invalid_or_error_by_gold"]) == len(heldout)


def test_benchmark_cli_refuses_without_models(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("ADAPTION_MODEL_ID", "BASE_LLM_MODEL_ID", "ADAPTION_API_KEY", "ADAPTION_BASE_URL", "GEMINI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    assert bench.main(["--data-dir", str(data_dir)]) == 2
    assert not (data_dir / "benchmark_report.json").exists()


# --------------------------------------------------------------------------- training


def _training_api(
    final_status: str,
    model_key: str = "model_id",
    *,
    processing_mode: str = "adapt",
) -> tuple[Handler, list[httpx.Request]]:
    seen: list[httpx.Request] = []
    ds_statuses = iter(["awaiting_input", "running", "succeeded"] if processing_mode == "adapt" else ["succeeded"])
    run_statuses = iter(["running", final_status])

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if request.method == "POST" and path.endswith("/datasets"):
            return httpx.Response(
                200,
                json={
                    "dataset_id": "ds-123",
                    "status": "pending",
                    "upload_instructions": {
                        "url": "https://s3.adaption.test/presigned/ds-123.jsonl",
                        "method": "PUT",
                        "s3_key": "uploads/ds-123.jsonl",
                    },
                },
            )
        if request.method == "PUT" and "s3.adaption.test" in str(request.url):
            return httpx.Response(200, text="")
        if request.method == "POST" and path.endswith("/datasets/ds-123/upload/complete"):
            return httpx.Response(200, json={"dataset_id": "ds-123", "status": "awaiting_input"})
        if request.method == "GET" and path.endswith("/datasets/ds-123/status"):
            return httpx.Response(200, json={"dataset_id": "ds-123", "status": next(ds_statuses), "row_count": 38})
        if request.method == "POST" and path.endswith("/datasets/ds-123/adapt"):
            return httpx.Response(
                200,
                json={
                    "run_id": "adapt-run-1",
                    "dataset_id": "ds-123",
                    "estimatedMinutes": 2.0,
                    "estimatedCreditsConsumed": 1.0,
                    "estimate": False,
                    "multimodalPricingApplied": False,
                },
            )
        if request.method == "POST" and path.endswith("/autoscientist"):
            return httpx.Response(
                200,
                json={
                    "id": "exp-789",
                    "dataset_id": "ds-123",
                    "model": "Qwen/Qwen3-8B",
                    "status": "pending",
                    "iterations_completed": 0,
                    "max_iterations": 3,
                    "target_win_rate": 0.8,
                    "training_method": "instruction",
                    "download_available": False,
                },
            )
        if request.method == "GET" and path.endswith("/autoscientist/exp-789"):
            status = next(run_statuses)
            body: dict[str, Any] = {
                "id": "exp-789",
                "dataset_id": "ds-123",
                "model": "Qwen/Qwen3-8B",
                "status": status,
                "iterations_completed": 2 if status == "succeeded" else 1,
                "max_iterations": 3,
                "target_win_rate": 0.8,
                "best_win_rate": 0.91 if status == "succeeded" else None,
                "training_method": "instruction",
                "download_available": status == "succeeded",
            }
            if status in ("succeeded", "completed"):
                body[model_key] = "adaption/darkpattern-court-ft-1"
            if status == "failed":
                body["error"] = "loss diverged"
            return httpx.Response(200, json=body)
        if request.method == "POST" and path.endswith("/stacks"):
            return httpx.Response(
                200,
                json={"id": "stk-1", "object": "stack", "name": "darkpattern-court-stack", "model_id": "stack/darkpattern-court-stack"},
            )
        return httpx.Response(404, text=f"unexpected route: {request.method} {request.url}")

    return handler, seen


def _train_config(*, create_stack: bool = False) -> train.TrainConfig:
    return train.TrainConfig(
        base_url="https://api.prod.adaptionlabs.ai/api/v1",
        api_key="k",
        base_model="Qwen/Qwen3-8B",
        create_stack=create_stack,
        poll_interval_s=0.0,
        settings=FAST,
    )


async def _no_sleep(_: float) -> None:
    return None


def test_training_uploads_adapts_polls_and_writes_manifest(scratch_dir: Path) -> None:
    handler, seen = _training_api("succeeded")
    manifest = asyncio.run(
        train.run_training(_train_config(), scratch_dir, transport=httpx.MockTransport(handler), sleep=_no_sleep)
    )
    assert manifest["status"] == "succeeded"
    assert manifest["adaption_model_id"] == "adaption/darkpattern-court-ft-1"
    on_disk = json.loads((scratch_dir / train.MANIFEST_FILE).read_text(encoding="utf-8"))
    assert on_disk["dataset_id"] == "ds-123"
    assert on_disk["adapt_run_id"] == "adapt-run-1"
    assert on_disk["experiment_id"] == "exp-789"
    assert on_disk["best_win_rate"] == 0.91
    assert on_disk["heldout_lock_sha256"] == json.loads((scratch_dir / gen.LOCK_FILE).read_text())["sha256"]

    create_req = json.loads(next(r for r in seen if r.url.path.endswith("/datasets")).content)
    assert create_req["source"]["processing_mode"] == "adapt"
    assert create_req["source"]["file_format"] == "jsonl"
    s3_put = next(r for r in seen if r.method == "PUT")
    assert "Authorization" not in s3_put.headers
    run_req = json.loads(next(r for r in seen if r.method == "POST" and r.url.path.endswith("/autoscientist")).content)
    assert run_req["dataset_id"] == "ds-123" and run_req["model"] == "Qwen/Qwen3-8B"

    adaption_lines = (scratch_dir / train.ADAPTION_TRAIN_FILE).read_text(encoding="utf-8").splitlines()
    heldout_ids = {r["flow_id"] for r in gen.load_jsonl(scratch_dir / gen.HELDOUT_FILE)}
    assert len(adaption_lines) == manifest["n_train"]
    for line in adaption_lines:
        row = json.loads(line)
        assert row["flow_id"] not in heldout_ids
        assert json.loads(row["prompt"])["flow_id"] == row["flow_id"]
        assert validate_classification_payload(json.loads(row["completion"])) == []


def test_training_can_create_inference_stack(scratch_dir: Path) -> None:
    handler, _ = _training_api("completed", model_key="output_name")
    manifest = asyncio.run(
        train.run_training(
            _train_config(create_stack=True), scratch_dir, transport=httpx.MockTransport(handler), sleep=_no_sleep
        )
    )
    assert manifest["status"] == "succeeded"
    assert manifest["stack_model_id"] == "stack/darkpattern-court-stack"


def test_training_records_failed_job(scratch_dir: Path) -> None:
    handler, _ = _training_api("failed")
    manifest = asyncio.run(
        train.run_training(_train_config(), scratch_dir, transport=httpx.MockTransport(handler), sleep=_no_sleep)
    )
    assert manifest["status"] == "failed"
    assert manifest["adaption_model_id"] is None
    assert "loss diverged" in manifest["failure_reason"]


def test_training_refuses_drifted_train_split(scratch_dir: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not upload when the split has drifted")

    with (scratch_dir / gen.TRAIN_FILE).open("a", encoding="utf-8") as handle:
        handle.write("\n")
    with pytest.raises(gen.HeldoutLockError, match="changed"):
        asyncio.run(
            train.run_training(_train_config(), scratch_dir, transport=httpx.MockTransport(handler), sleep=_no_sleep)
        )


def test_training_config_requires_credentials() -> None:
    args = train._parse_args([])
    config = train.TrainConfig.from_env(args, {"ADAPTION_API_KEY": "k"})
    assert config.base_url == DEFAULT_ADAPTION_BASE_URL
    with pytest.raises(AdaptionConfigError, match="ADAPTION_API_KEY"):
        train.TrainConfig.from_env(args, {"ADAPTION_BASE_URL": "https://x.test"})
