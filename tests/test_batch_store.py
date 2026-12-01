from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.pipeline.batch_store import (
    BatchStore,
    artifact_is_valid,
    atomic_write_json,
    write_artifact_sidecar,
)


def make_input(tmp_path: Path, name: str = "input.png", content: bytes = b"image") -> Path:
    path = tmp_path / name
    path.write_bytes(content)
    return path


def open_store(tmp_path: Path, source: Path, **overrides):
    options = {
        "output_root": tmp_path / "out",
        "mode": "demo",
        "params": {"seed": 42},
        "engine_fingerprint": {"engine": "demo"},
        "max_attempts": 3,
    }
    options.update(overrides)
    return BatchStore.open_or_create([str(source)], **options)


def test_manifest_is_atomic_and_has_required_fields(tmp_path: Path):
    source = make_input(tmp_path)
    store = open_store(tmp_path, source)
    payload = json.loads(store.path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["batch_id"] == store.batch_id
    assert payload["revision"] >= 1
    assert payload["status"] == "QUEUED"
    assert payload["max_attempts"] == 3
    assert payload["params"] == {"seed": 42}
    assert set(payload["items"][0]) >= {
        "item_key", "input", "input_sha256", "status", "attempts", "job_ids", "next_retry_at",
        "last_error", "retryable", "artifact", "started_at", "finished_at",
    }
    assert (store.path.parent / "latest.json").is_file()
    assert not list(store.path.parent.glob("*.tmp"))


def test_atomic_write_replaces_existing_json(tmp_path: Path):
    path = tmp_path / "state.json"
    atomic_write_json(path, {"value": 1})
    atomic_write_json(path, {"value": 2})
    assert json.loads(path.read_text(encoding="utf-8")) == {"value": 2}
    assert not list(tmp_path.glob("*.tmp"))


def test_resume_recovers_running_through_interrupted_to_queued(tmp_path: Path):
    source = make_input(tmp_path)
    store = open_store(tmp_path, source)
    key = store.items[0]["item_key"]
    store.start_attempt(key)
    assert store.items[0]["status"] == "RUNNING"

    recovered = open_store(tmp_path, source, resume=True)
    assert recovered.batch_id == store.batch_id
    assert recovered.items[0]["status"] == "QUEUED"
    assert recovered.items[0]["attempts"] == 1
    assert recovered.items[0]["last_error"]


def test_retryable_failure_waits_before_recovery(tmp_path: Path):
    source = make_input(tmp_path)
    store = open_store(tmp_path, source, max_attempts=2)
    key = store.items[0]["item_key"]
    store.start_attempt(key)
    store.mark_failed(
        key, "job-1", code="ENGINE_RUN_FAILED", message="failed", retryable=True, retry_delay=5,
    )

    assert store.items[0]["status"] == "RETRY_WAIT"
    assert store.items[0]["next_retry_at"] is not None
    assert store.data["status"] == "RUNNING"
    persisted = BatchStore.load(store.path)
    assert persisted.items[0]["status"] == "RETRY_WAIT"

    recovered = open_store(tmp_path, source, max_attempts=2, resume=True)
    assert recovered.items[0]["status"] == "QUEUED"
    assert recovered.items[0]["finished_at"] is None
    recovered.start_attempt(key)
    recovered.mark_failed(key, "job-2", code="ENGINE_RUN_FAILED", message="failed", retryable=True)
    assert recovered.items[0]["status"] == "FAILED"
    assert recovered.items[0]["next_retry_at"] is None
    assert recovered.data["status"] == "FAILED"


def test_retry_limit_and_parameter_change_create_distinct_manifest(tmp_path: Path):
    source = make_input(tmp_path)
    store = open_store(tmp_path, source, max_attempts=1)
    key = store.items[0]["item_key"]
    store.start_attempt(key)
    store.mark_failed(key, "job-1", code="ENGINE_RUN_FAILED", message="failed", retryable=True)
    recovered = open_store(tmp_path, source, max_attempts=1, resume=True)
    assert recovered.items[0]["status"] == "FAILED"
    assert recovered.items[0]["attempts"] == 1

    old_bytes = store.path.read_bytes()
    changed = open_store(tmp_path, source, params={"seed": 43}, resume=True)
    assert changed.batch_id != store.batch_id
    assert changed.path != store.path
    assert store.path.read_bytes() == old_bytes


def test_custom_state_file_can_be_resumed(tmp_path: Path):
    source = make_input(tmp_path)
    state_file = tmp_path / "custom" / "manifest.json"
    store = open_store(tmp_path, source, state_file=state_file)
    key = store.items[0]["item_key"]
    store.start_attempt(key)
    recovered = open_store(tmp_path, source, state_file=state_file, resume=True)
    assert recovered.path == state_file.resolve()
    assert recovered.items[0]["status"] == "QUEUED"
    assert recovered.items[0]["attempts"] == 1


def test_missing_explicit_state_file_does_not_resume_latest(tmp_path: Path) -> None:
    source = make_input(tmp_path)
    store_a = open_store(tmp_path, source)
    state_file_a = store_a.path
    bytes_a = state_file_a.read_bytes()
    latest = json.loads((state_file_a.parent / "latest.json").read_text(encoding="utf-8"))
    assert latest["batch_id"] == store_a.batch_id
    assert latest["state_file"] == str(state_file_a)
    state_file_b = tmp_path / "custom" / "B.json"

    store_b = open_store(tmp_path, source, state_file=state_file_b, resume=True)

    assert store_b.path == state_file_b.resolve()
    assert store_b.path != state_file_a
    assert store_b.data["status"] == "QUEUED"
    assert store_b.data["revision"] == 1
    assert [item["status"] for item in store_b.items] == ["QUEUED"]
    assert store_b.items[0]["attempts"] == 0
    assert state_file_a.read_bytes() == bytes_a


def test_success_requires_matching_artifact_sidecar_hash(tmp_path: Path):
    source = make_input(tmp_path)
    store = open_store(tmp_path, source)
    key = store.items[0]["item_key"]
    store.start_attempt(key)
    artifact_path = tmp_path / "out" / "layer.png"
    artifact_path.write_bytes(b"artifact")
    artifact = write_artifact_sidecar(artifact_path, format_name="png")
    store.mark_succeeded(key, "job-1", artifact)
    assert artifact_is_valid(artifact)

    resumed = open_store(tmp_path, source, resume=True)
    assert resumed.items[0]["status"] == "SUCCEEDED"

    artifact_path.write_bytes(b"tampered")
    assert not artifact_is_valid(artifact)
    recovered = open_store(tmp_path, source, resume=True)
    assert recovered.items[0]["status"] == "QUEUED"
    assert recovered.items[0]["attempts"] == 1


def test_resume_prefers_deterministic_path_after_another_batch(tmp_path: Path) -> None:
    source_a = make_input(tmp_path, "a.png", b"a")
    source_b = make_input(tmp_path, "b.png", b"b")
    store_a = open_store(tmp_path, source_a)
    store_b = open_store(tmp_path, source_b)
    store_b_bytes = store_b.path.read_bytes()

    resumed_a = open_store(tmp_path, source_a, resume=True)

    assert resumed_a.batch_id == store_a.batch_id
    assert resumed_a.path == store_a.path
    assert resumed_a.items[0]["input"] == str(source_a)
    assert store_b.path.read_bytes() == store_b_bytes
    latest = json.loads((store_a.path.parent / "latest.json").read_text(encoding="utf-8"))
    assert latest["batch_id"] == store_a.batch_id


def test_resume_rejects_corrupt_deterministic_manifest_without_overwrite(tmp_path: Path) -> None:
    source = make_input(tmp_path)
    store = open_store(tmp_path, source)
    store.path.write_text("{broken", encoding="utf-8")
    corrupt_bytes = store.path.read_bytes()

    with pytest.raises(ValueError, match="无法加载批量清单"):
        open_store(tmp_path, source, resume=True)

    assert store.path.read_bytes() == corrupt_bytes


def test_resume_rejects_deterministic_manifest_batch_id_mismatch(tmp_path: Path) -> None:
    source = make_input(tmp_path)
    store = open_store(tmp_path, source)
    payload = json.loads(store.path.read_text(encoding="utf-8"))
    payload["batch_id"] = "another-batch"
    atomic_write_json(store.path, payload)
    mismatch_bytes = store.path.read_bytes()

    with pytest.raises(ValueError, match="batch_id mismatch"):
        open_store(tmp_path, source, resume=True)

    assert store.path.read_bytes() == mismatch_bytes


@pytest.mark.parametrize("resume", [False, True])
def test_explicit_state_file_batch_id_mismatch_never_overwrites(tmp_path: Path, resume: bool) -> None:
    source = make_input(tmp_path)
    state_file = tmp_path / "custom" / "manifest.json"
    open_store(tmp_path, source, state_file=state_file)
    original_bytes = state_file.read_bytes()

    with pytest.raises(ValueError, match="batch_id mismatch"):
        open_store(tmp_path, source, params={"seed": 43}, state_file=state_file, resume=resume)

    assert state_file.read_bytes() == original_bytes
