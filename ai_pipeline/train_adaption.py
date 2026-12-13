"""Train and adapt the DarkPattern-Court classifier on the Adaption production API.

Steps
-----
1. Auto-load ``.env`` (repo root) and ``backend/.env`` via ``python-dotenv``.
2. Re-verify the held-out lock and refuse to train if ``train.jsonl`` has
   drifted or overlaps with ``heldout_test.jsonl``.
3. Convert ``data/train.jsonl`` into:
   - ``data/train_adaption.jsonl`` (tabular ``flow_id``, ``prompt``, ``completion`` columns
     for Adaption's ``/api/v1/datasets`` & AutoScientist pipeline), and
   - ``data/train_chat.jsonl`` (OpenAI chat messages matching :func:`build_messages`).
4. Execute Adaption's production dataset + adaptation + AutoScientist workflow
   (``https://api.prod.adaptionlabs.ai/api/v1``):
   - ``POST /datasets`` -> presigned S3 ``PUT`` -> ``POST /datasets/{id}/upload/complete``
   - Poll ``GET /datasets/{id}/status`` (triggering ``POST /datasets/{id}/adapt`` when
     ``processing_mode == "adapt"`` / status ``awaiting_input``) until ``succeeded``
   - ``POST /autoscientist`` (and optionally poll ``GET /autoscientist/{experiment_id}``)
   - Optionally ``POST /stacks`` when ``--create-stack`` is passed with a hosted model
5. Write ``data/adaption_manifest.json`` with ``dataset_id``, ``experiment_id``,
   status, metrics, and any resolved ``adaption_model_id`` / ``stack_model_id``.

Environment
-----------
``ADAPTION_API_KEY``       Bearer token for Adaption (required).
``ADAPTION_BASE_URL``      Defaults to ``https://api.prod.adaptionlabs.ai/api/v1``.
``ADAPTION_BASE_MODEL``    Optional base model ID (otherwise AutoScientist selects one).

Usage::

    python -m ai_pipeline.train_adaption
    python -m ai_pipeline.train_adaption --mode adapt --base-model <model-id>
    python -m ai_pipeline.train_adaption --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Final, Literal, Mapping, Sequence

import httpx

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

from ai_pipeline.adaption_client import (  # noqa: E402
    DEFAULT_ADAPTION_BASE_URL,
    AdaptionAPIError,
    AdaptionConfigError,
    AdaptionError,
    ClientSettings,
    build_messages,
    build_system_prompt,
    build_user_payload,
    normalize_adaption_base_url,
    send_with_retries,
    validate_classification_payload,
)
from ai_pipeline.generate_dataset import (  # noqa: E402
    DEFAULT_DATA_DIR,
    TRAIN_FILE,
    HeldoutLockError,
    load_jsonl,
    verify_heldout_lock,
)

__all__ = [
    "ADAPTION_TRAIN_FILE",
    "CHAT_FILE",
    "MANIFEST_FILE",
    "TrainConfig",
    "JsonLogFormatter",
    "load_env_files",
    "build_adaption_dataset_file",
    "build_chat_training_file",
    "prepare_training_data",
    "run_training",
    "main",
]

ADAPTION_TRAIN_FILE: Final[str] = "train_adaption.jsonl"
CHAT_FILE: Final[str] = "train_chat.jsonl"
MANIFEST_FILE: Final[str] = "adaption_manifest.json"
DATASET_SUCCESS_STATES: Final[frozenset[str]] = frozenset({"succeeded", "completed", "ready"})
DATASET_FAILURE_STATES: Final[frozenset[str]] = frozenset({"failed", "error", "cancelled"})
SUCCESS_STATES: Final[frozenset[str]] = frozenset({"succeeded", "completed"})
FAILURE_STATES: Final[frozenset[str]] = frozenset({"failed", "cancelled", "canceled", "error"})
_MODEL_ID_KEYS: Final[tuple[str, ...]] = ("adaption_model_id", "model_id", "fine_tuned_model", "output_name")

logger = logging.getLogger("consent_forensics.train_adaption")

Sleep = Callable[[float], Awaitable[None]]


def load_env_files() -> None:
    """Load ``.env`` from repo root and ``backend/.env`` without overriding exported env vars."""
    if load_dotenv is None or os.environ.get("PYTEST_CURRENT_TEST"):
        return
    repo_root = Path(__file__).resolve().parents[1]
    for candidate in (repo_root / ".env", repo_root / "backend" / ".env"):
        if candidate.is_file():
            load_dotenv(candidate, override=False)


class JsonLogFormatter(logging.Formatter):
    """One JSON object per log line: ts, level, event, plus structured fields."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="seconds"),
            "level": record.levelname.lower(),
            "event": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, Mapping):
            entry.update(fields)
        return json.dumps(entry, ensure_ascii=False, default=str)


def _log(event: str, **fields: Any) -> None:
    logger.info(event, extra={"fields": fields})


@dataclass(frozen=True, slots=True)
class TrainConfig:
    api_key: str
    base_url: str = DEFAULT_ADAPTION_BASE_URL
    base_model: str = ""
    dataset_id: str = ""
    dataset_name: str = "darkpattern-court-india"
    processing_mode: Literal["adapt", "raw"] = "adapt"
    training_method: Literal["instruction", "alignment"] = "instruction"
    datasets_path: str = "/datasets"
    autoscientist_path: str = "/autoscientist"
    stacks_path: str = "/stacks"
    create_stack: bool = False
    stack_name: str = "darkpattern-court-stack"
    n_epochs: int | None = None
    learning_rate: float | None = None
    batch_size: int | None = None
    wait_for_autoscientist: bool = True
    poll_interval_s: float = 10.0
    max_wait_s: float = 4 * 3600.0
    settings: ClientSettings = field(default_factory=ClientSettings)

    @classmethod
    def from_env(cls, args: argparse.Namespace, env: Mapping[str, str] | None = None) -> TrainConfig:
        source = os.environ if env is None else env
        base_url = normalize_adaption_base_url(source.get("ADAPTION_BASE_URL"))
        api_key = source.get("ADAPTION_API_KEY", "").strip()
        if not api_key:
            raise AdaptionConfigError("missing configuration: ADAPTION_API_KEY")
        base_model = (args.base_model or source.get("ADAPTION_BASE_MODEL", "")).strip()
        return cls(
            base_url=base_url,
            api_key=api_key,
            base_model=base_model,
            dataset_id=(args.dataset_id or "").strip(),
            dataset_name=args.dataset_name,
            processing_mode=args.mode,
            datasets_path=source.get("ADAPTION_DATASETS_PATH", "/datasets").rstrip("/"),
            autoscientist_path=source.get("ADAPTION_AUTOSCIENTIST_PATH", "/autoscientist").rstrip("/"),
            stacks_path=source.get("ADAPTION_STACKS_PATH", "/stacks").rstrip("/"),
            create_stack=args.create_stack,
            stack_name=args.stack_name,
            n_epochs=args.epochs,
            learning_rate=args.learning_rate,
            batch_size=args.batch_size,
            wait_for_autoscientist=not args.no_wait,
            poll_interval_s=args.poll_interval,
            max_wait_s=args.max_wait,
            settings=ClientSettings.from_env(source),
        )

    def hyperparameters(self) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if self.n_epochs is not None:
            params["n_epochs"] = self.n_epochs
        if self.learning_rate is not None:
            params["learning_rate"] = self.learning_rate
        if self.batch_size is not None:
            params["batch_size"] = self.batch_size
        return params


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def build_adaption_dataset_file(records: Sequence[Mapping[str, Any]]) -> bytes:
    """Tabular ``prompt``/``completion`` JSONL matching :func:`build_user_payload` and strict output JSON."""
    lines: list[str] = []
    for record in records:
        label = record["label"]
        errors = validate_classification_payload(label)
        if errors:
            raise ValueError(f"{record['flow_id']}: gold label is not a valid model output: {errors}")
        row = {
            "flow_id": record["flow_id"],
            "prompt": build_user_payload(
                record["state_transition_graph"], record["choice_asymmetry_metrics"], record["flow_id"]
            ),
            "completion": json.dumps(label, ensure_ascii=False),
        }
        lines.append(json.dumps(row, ensure_ascii=False))
    return ("\n".join(lines) + "\n").encode("utf-8")


def build_chat_training_file(records: Sequence[Mapping[str, Any]]) -> bytes:
    """OpenAI chat-format JSONL whose prompts match :func:`build_messages`."""
    lines: list[str] = []
    for record in records:
        label = record["label"]
        errors = validate_classification_payload(label)
        if errors:
            raise ValueError(f"{record['flow_id']}: gold label is not a valid model output: {errors}")
        messages = build_messages(
            record["state_transition_graph"], record["choice_asymmetry_metrics"], record["flow_id"]
        )
        messages.append({"role": "assistant", "content": json.dumps(label, ensure_ascii=False)})
        lines.append(json.dumps({"messages": messages}, ensure_ascii=False))
    return ("\n".join(lines) + "\n").encode("utf-8")


def prepare_training_data(data_dir: Path) -> tuple[list[dict[str, Any]], bytes, bytes, dict[str, Any]]:
    """Leakage guard + dataset/chat serialization. Returns (records, adaption_bytes, chat_bytes, lock)."""
    lock = verify_heldout_lock(data_dir)
    train_path = data_dir / TRAIN_FILE
    if _sha256(train_path.read_bytes()) != lock["train_sha256"]:
        raise HeldoutLockError(f"{TRAIN_FILE} changed after the held-out split was locked")
    records = load_jsonl(train_path)
    if any(r.get("split") != "train" for r in records):
        raise HeldoutLockError(f"{TRAIN_FILE} contains records not assigned to the train split")
    adaption_bytes = build_adaption_dataset_file(records)
    chat_bytes = build_chat_training_file(records)
    (data_dir / ADAPTION_TRAIN_FILE).write_bytes(adaption_bytes)
    (data_dir / CHAT_FILE).write_bytes(chat_bytes)
    return records, adaption_bytes, chat_bytes, lock


def _extract_model_id(payload: Mapping[str, Any]) -> str | None:
    for key in _MODEL_ID_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


async def _upload_dataset(
    http: httpx.AsyncClient,
    config: TrainConfig,
    dataset_bytes: bytes,
    *,
    s3_transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[str, str]:
    """Create dataset -> upload bytes to presigned S3 URL -> complete upload."""
    source_payload: dict[str, Any] = {
        "file_format": "jsonl",
        "name": config.dataset_name,
        "processing_mode": config.processing_mode,
    }
    if config.processing_mode == "raw":
        source_payload["column_mapping"] = {"prompt": "prompt", "completion": "completion"}

    _log(
        "dataset_create_started",
        file=ADAPTION_TRAIN_FILE,
        bytes=len(dataset_bytes),
        processing_mode=config.processing_mode,
    )
    resp, attempts = await send_with_retries(
        http, "POST", config.datasets_path, config.settings, json={"source": source_payload}
    )
    created = resp.json()
    dataset_id = str(created.get("dataset_id") or created.get("id") or "")
    if not dataset_id:
        raise AdaptionError(f"POST {config.datasets_path} returned no dataset_id: {created}")
    dataset_status = str(created.get("status", "pending")).lower()
    upload_instructions = created.get("upload_instructions")

    if isinstance(upload_instructions, Mapping) and upload_instructions.get("url"):
        presigned_url = str(upload_instructions["url"])
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(120.0, connect=15.0),
            transport=s3_transport,
        ) as s3_http:
            put_resp, put_attempts = await send_with_retries(
                s3_http,
                str(upload_instructions.get("method") or "PUT").upper(),
                presigned_url,
                config.settings,
                content=dataset_bytes,
                headers={"Content-Length": str(len(dataset_bytes))},
            )
            _log("dataset_s3_upload_completed", dataset_id=dataset_id, status_code=put_resp.status_code, attempts=put_attempts)

        complete_resp, _ = await send_with_retries(
            http,
            "POST",
            f"{config.datasets_path}/{dataset_id}/upload/complete",
            config.settings,
            json={"file_size_bytes": len(dataset_bytes), "sha256": _sha256(dataset_bytes)},
        )
        complete_body = complete_resp.json()
        dataset_status = str(complete_body.get("status", dataset_status)).lower()
        _log("dataset_upload_completed", dataset_id=dataset_id, status=dataset_status, attempts=attempts)
    else:
        _log("dataset_created_without_presigned_put", dataset_id=dataset_id, status=dataset_status)

    return dataset_id, dataset_status


async def _wait_and_adapt_dataset(
    http: httpx.AsyncClient,
    config: TrainConfig,
    dataset_id: str,
    initial_status: str,
    *,
    sleep: Sleep,
) -> tuple[str, str | None]:
    """Wait for ingestion, trigger ``/adapt`` if ``awaiting_input``, and wait until ready."""
    status = initial_status
    adapt_run_id: str | None = None
    adapt_triggered = False
    clock_start = time.monotonic()

    while True:
        status_resp, _ = await send_with_retries(
            http, "GET", f"{config.datasets_path}/{dataset_id}/status", config.settings
        )
        body = status_resp.json()
        status = str(body.get("status", status)).lower()
        _log("dataset_status", dataset_id=dataset_id, status=status, row_count=body.get("row_count"))

        if status == "awaiting_input" and not adapt_triggered:
            adapt_triggered = True
            adapt_payload = {
                "column_mapping": {"prompt": "prompt", "completion": "completion"},
                "training_type": "instruction_dataset",
                "brand_controls": {"blueprint": build_system_prompt()},
            }
            adapt_resp, _ = await send_with_retries(
                http, "POST", f"{config.datasets_path}/{dataset_id}/adapt", config.settings, json=adapt_payload
            )
            adapt_data = adapt_resp.json()
            adapt_run_id = str(adapt_data["run_id"]) if adapt_data.get("run_id") else None
            _log(
                "dataset_adapt_started",
                dataset_id=dataset_id,
                adapt_run_id=adapt_run_id,
                estimated_credits=adapt_data.get("estimatedCreditsConsumed"),
            )
            await sleep(config.poll_interval_s)
            continue

        if status in DATASET_SUCCESS_STATES:
            return status, adapt_run_id
        if status in DATASET_FAILURE_STATES:
            raise AdaptionError(f"dataset {dataset_id} failed during processing: {body.get('error_data') or body}")
        if time.monotonic() - clock_start >= config.max_wait_s:
            raise AdaptionError(f"dataset {dataset_id} did not finish processing within {config.max_wait_s:.0f}s")
        await sleep(config.poll_interval_s)


async def run_training(
    config: TrainConfig,
    data_dir: Path,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    s3_transport: httpx.AsyncBaseTransport | None = None,
    sleep: Sleep = asyncio.sleep,
) -> dict[str, Any]:
    """Upload dataset to Adaption, adapt/train via AutoScientist, and write the manifest."""
    records, adaption_bytes, chat_bytes, lock = prepare_training_data(data_dir)
    started_at = _now()
    manifest: dict[str, Any] = {
        "status": "pending",
        "adaption_model_id": None,
        "stack_id": None,
        "stack_model_id": None,
        "base_model": config.base_model or None,
        "dataset_id": None,
        "dataset_status": None,
        "adapt_run_id": None,
        "experiment_id": None,
        "best_win_rate": None,
        "iterations_completed": 0,
        "download_available": False,
        "train_file": TRAIN_FILE,
        "train_sha256": lock["train_sha256"],
        "n_train": len(records),
        "adaption_file": ADAPTION_TRAIN_FILE,
        "adaption_file_sha256": _sha256(adaption_bytes),
        "chat_file": CHAT_FILE,
        "chat_file_sha256": _sha256(chat_bytes),
        "heldout_lock_sha256": lock["sha256"],
        "n_heldout": lock["n"],
        "processing_mode": config.processing_mode,
        "training_method": config.training_method,
        "hyperparameters": config.hyperparameters(),
        "api": {
            "base_url": config.base_url,
            "datasets_path": config.datasets_path,
            "autoscientist_path": config.autoscientist_path,
            "stacks_path": config.stacks_path,
        },
        "started_at": started_at,
        "finished_at": None,
        "failure_reason": None,
        "last_run_payload": None,
    }
    manifest_path = data_dir / MANIFEST_FILE

    def persist() -> None:
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    effective_s3_transport = s3_transport if s3_transport is not None else transport

    async with httpx.AsyncClient(
        base_url=config.base_url,
        headers={"Authorization": f"Bearer {config.api_key}", "Accept": "application/json"},
        timeout=config.settings.httpx_timeout(),
        limits=config.settings.httpx_limits(),
        transport=transport,
    ) as http:
        if config.dataset_id:
            dataset_id = config.dataset_id
            dataset_status = "pending"
            _log("dataset_reused", dataset_id=dataset_id)
        else:
            dataset_id, dataset_status = await _upload_dataset(
                http, config, adaption_bytes, s3_transport=effective_s3_transport
            )
        manifest.update(dataset_id=dataset_id, dataset_status=dataset_status)
        persist()

        final_ds_status, adapt_run_id = await _wait_and_adapt_dataset(
            http, config, dataset_id, dataset_status, sleep=sleep
        )
        manifest.update(dataset_status=final_ds_status, adapt_run_id=adapt_run_id)
        persist()

        run_payload: dict[str, Any] | None = None
        attempts = 1
        try:
            existing_resp, _ = await send_with_retries(
                http,
                "GET",
                config.autoscientist_path,
                config.settings,
                params={"dataset_id": dataset_id},
            )
            runs = existing_resp.json().get("runs") or []
            for candidate in runs:
                c_status = str(candidate.get("status", "")).lower()
                if c_status in ("pending", "running") or c_status in SUCCESS_STATES:
                    run_payload = dict(candidate)
                    _log("autoscientist_resumed", experiment_id=run_payload.get("id"), status=c_status)
                    break
        except AdaptionAPIError:
            pass

        if run_payload is None:
            launch_body: dict[str, Any] = {
                "dataset_id": dataset_id,
                "training_method": config.training_method,
            }
            if config.base_model:
                launch_body["model"] = config.base_model
            if config.hyperparameters():
                launch_body["hyperparams"] = config.hyperparameters()

            # Use a direct POST here so an active-run 409 Conflict isn't retried into a 429 rate limit.
            post_resp = await http.post(config.autoscientist_path, json=launch_body)
            if post_resp.status_code == 409:
                existing_resp, _ = await send_with_retries(
                    http,
                    "GET",
                    config.autoscientist_path,
                    config.settings,
                    params={"dataset_id": dataset_id},
                )
                runs = existing_resp.json().get("runs") or []
                if not runs:
                    raise AdaptionAPIError(post_resp.status_code, post_resp.text, retryable=False)
                run_payload = dict(runs[0])
                _log("autoscientist_resumed_after_conflict", experiment_id=run_payload.get("id"))
            elif post_resp.status_code >= 400:
                raise AdaptionAPIError(post_resp.status_code, post_resp.text, retryable=False)
            else:
                run_payload = dict(post_resp.json())

        assert run_payload is not None
        experiment_id = str(run_payload["id"])
        resolved_base_model = run_payload.get("model") or config.base_model or None
        status = str(run_payload.get("status", "pending")).lower()
        manifest.update(
            experiment_id=experiment_id,
            base_model=resolved_base_model,
            status=status,
            iterations_completed=run_payload.get("iterations_completed", 0),
            best_win_rate=run_payload.get("best_win_rate"),
            download_available=bool(run_payload.get("download_available", False)),
            last_run_payload=run_payload,
        )
        persist()
        _log(
            "autoscientist_created",
            experiment_id=experiment_id,
            dataset_id=dataset_id,
            status=status,
            model=resolved_base_model,
            attempts=attempts,
        )

        if config.wait_for_autoscientist:
            clock_start = time.monotonic()
            previous_status = status
            while True:
                if status in SUCCESS_STATES:
                    manifest["status"] = "succeeded"
                    model_id = _extract_model_id(run_payload)
                    if model_id:
                        manifest["adaption_model_id"] = model_id
                    break
                if status in FAILURE_STATES:
                    manifest["status"] = "failed"
                    manifest["failure_reason"] = str(run_payload.get("error") or f"run ended with status {status!r}")
                    break
                if time.monotonic() - clock_start >= config.max_wait_s:
                    manifest["status"] = "timeout"
                    manifest["failure_reason"] = f"autoscientist run still {status!r} after {config.max_wait_s:.0f}s"
                    break

                await sleep(config.poll_interval_s)
                poll_resp, _ = await send_with_retries(
                    http, "GET", f"{config.autoscientist_path}/{experiment_id}", config.settings
                )
                run_payload = poll_resp.json()
                status = str(run_payload.get("status", "unknown")).lower()
                manifest.update(
                    status=status,
                    base_model=run_payload.get("model") or manifest["base_model"],
                    iterations_completed=run_payload.get("iterations_completed", manifest["iterations_completed"]),
                    best_win_rate=run_payload.get("best_win_rate"),
                    download_available=bool(run_payload.get("download_available", False)),
                    last_run_payload=run_payload,
                )
                if status != previous_status:
                    _log(
                        "autoscientist_status",
                        experiment_id=experiment_id,
                        status=status,
                        iterations_completed=manifest["iterations_completed"],
                        best_win_rate=manifest["best_win_rate"],
                    )
                    previous_status = status

        if config.create_stack:
            stack_data: dict[str, Any] | None = None
            try:
                stacks_resp, _ = await send_with_retries(http, "GET", config.stacks_path, config.settings)
                for item in stacks_resp.json().get("data") or []:
                    if isinstance(item, Mapping) and item.get("name") == config.stack_name:
                        stack_data = dict(item)
                        _log("stack_reused", stack_id=stack_data.get("id"), stack_model_id=stack_data.get("model_id"))
                        break
            except AdaptionAPIError:
                pass

            if stack_data is None:
                stack_model = manifest["base_model"] or ""
                try:
                    models_resp, _ = await send_with_retries(
                        http, "GET", "/models", config.settings, params={"type": "hosted"}
                    )
                    hosted = [
                        str(item["id"])
                        for item in (models_resp.json().get("data") or [])
                        if isinstance(item, Mapping) and item.get("id")
                    ]
                    if hosted and stack_model not in hosted:
                        for preferred in ("qwen3.8-27b", "gemma-4-31b-it", "deepseek-v4-flash"):
                            if preferred in hosted:
                                stack_model = preferred
                                break
                        else:
                            stack_model = hosted[0]
                except AdaptionAPIError:
                    pass

                if stack_model:
                    stack_resp, _ = await send_with_retries(
                        http,
                        "POST",
                        config.stacks_path,
                        config.settings,
                        json={
                            "name": config.stack_name,
                            "model": stack_model,
                            "tools": [],
                            "self_improvement": True,
                        },
                    )
                    stack_data = stack_resp.json()
                    _log("stack_created", stack_id=stack_data.get("id"), stack_model_id=stack_data.get("model_id"), model=stack_model)

            if stack_data is not None:
                manifest["stack_id"] = stack_data.get("id")
                manifest["stack_model_id"] = stack_data.get("model_id")
                if not manifest["adaption_model_id"] and stack_data.get("model_id"):
                    manifest["adaption_model_id"] = str(stack_data["model_id"])

    manifest["finished_at"] = _now()
    persist()
    _log(
        "training_finished",
        status=manifest["status"],
        dataset_id=manifest["dataset_id"],
        experiment_id=manifest["experiment_id"],
        adaption_model_id=manifest["adaption_model_id"],
        manifest=str(manifest_path),
    )
    return manifest


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--base-model", default=None, help="optional AutoScientist base model ID (from GET /autoscientist/models)")
    parser.add_argument("--dataset-id", default="", help="existing Adaption dataset_id to resume instead of re-uploading")
    parser.add_argument("--dataset-name", default="darkpattern-court-india")
    parser.add_argument("--mode", choices=("adapt", "raw"), default="adapt", help="Adaption dataset ingestion mode (default: adapt)")
    parser.add_argument("--epochs", type=int, default=None, help="optional AutoScientist n_epochs override")
    parser.add_argument("--learning-rate", type=float, default=None, help="optional AutoScientist learning_rate override")
    parser.add_argument("--batch-size", type=int, default=None, help="optional AutoScientist batch_size override")
    parser.add_argument("--create-stack", action="store_true", help="also create an Adaption inference stack for POST /responses")
    parser.add_argument("--stack-name", default="darkpattern-court-stack")
    parser.add_argument("--no-wait", action="store_true", help="launch AutoScientist and exit without polling until completion")
    parser.add_argument("--poll-interval", type=float, default=10.0, help="seconds between status polls")
    parser.add_argument("--max-wait", type=float, default=4 * 3600.0, help="give up polling after this many seconds")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="verify the held-out lock and build train_adaption.jsonl + train_chat.jsonl without calling the API",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    load_env_files()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonLogFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    args = _parse_args(argv)
    try:
        if args.dry_run:
            records, adaption_bytes, chat_bytes, lock = prepare_training_data(args.data_dir)
            _log(
                "dry_run_ok",
                n_train=len(records),
                n_heldout=lock["n"],
                adaption_file=str(args.data_dir / ADAPTION_TRAIN_FILE),
                adaption_sha256=_sha256(adaption_bytes),
                chat_file=str(args.data_dir / CHAT_FILE),
                chat_sha256=_sha256(chat_bytes),
            )
            return 0
        config = TrainConfig.from_env(args)
        manifest = asyncio.run(run_training(config, args.data_dir))
    except (AdaptionConfigError, HeldoutLockError) as exc:
        logger.error("configuration_error", extra={"fields": {"error": str(exc)}})
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    except AdaptionAPIError as exc:
        logger.error("api_error", extra={"fields": {"status_code": exc.status_code, "body": exc.body[:500]}})
        print(f"Adaption API error ({exc.status_code}): {exc.body[:500]}", file=sys.stderr)
        return 1
    except AdaptionError as exc:
        logger.error("adaption_error", extra={"fields": {"error": str(exc)}})
        print(f"Adaption error: {exc}", file=sys.stderr)
        return 1

    print("\n--- Adaption Training Manifest Summary ---")
    print(f"Dataset ID:      {manifest['dataset_id']} (status={manifest['dataset_status']})")
    print(f"Experiment ID:   {manifest['experiment_id']} (status={manifest['status']})")
    print(f"Resolved Model:  {manifest.get('base_model')}")
    print(f"Best Win Rate:   {manifest.get('best_win_rate')}")
    print(f"Manifest Path:   {args.data_dir / MANIFEST_FILE}")

    if manifest.get("adaption_model_id"):
        print(f"\nHosted/Stack model ready! Add to backend/.env:")
        print(f"ADAPTION_BASE_URL={config.base_url}")
        print(f"ADAPTION_MODEL_ID={manifest['adaption_model_id']}")
        print("Then run: python -m ai_pipeline.evaluate_benchmark")
    elif manifest["status"] in ("succeeded", "pending", "running"):
        print(
            "\nNext steps on Adaption (https://app.adaptionlabs.ai):\n"
            f"1. Track AutoScientist run '{manifest['experiment_id']}' or deploy/attach a Stack under\n"
            "   AutoScientist / Inference Stacks at https://app.adaptionlabs.ai\n"
            f"2. Or run again with --create-stack, or download the trained artifact via:\n"
            f"   GET {config.base_url}/autoscientist/{manifest['experiment_id']}/download\n"
            "3. Set ADAPTION_BASE_URL=https://api.prod.adaptionlabs.ai/api/v1 and\n"
            "   ADAPTION_MODEL_ID=<hosted-model-or-stack-id> in backend/.env, then run:\n"
            "   python -m ai_pipeline.evaluate_benchmark"
        )

    if manifest["status"] == "failed":
        print(f"Failure reason: {manifest.get('failure_reason')}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
