"""Atomic, resumable manifests for the CLI batch runner.

The manifest is the source of truth for progress.  Output filenames are never
used to infer completion: a successful item is reusable only when its artifact
sidecar still matches the file's SHA-256 digest.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 1
TERMINAL_ITEM_STATES = {"SUCCEEDED", "CANCELLED"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_json(path: Path, payload: Any) -> None:
    """Write JSON through a same-directory temporary file and ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp = Path(raw_tmp)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        _fsync_directory(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


def _fsync_directory(path: Path) -> None:
    """Best-effort directory sync; Windows does not support opening directories."""
    if os.name == "nt":
        return
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def lightweight_file_fingerprint(path: Path) -> dict[str, Any] | None:
    """Fingerprint a script or model index using metadata only, never weights."""
    try:
        stat = path.stat()
    except OSError:
        return None
    return {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def lightweight_fingerprint(paths: Iterable[Path]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for path in sorted((Path(item) for item in paths), key=lambda item: str(item)):
        result[str(path)] = lightweight_file_fingerprint(path)
    return result


def input_sha256(path: str | Path) -> str:
    return sha256_file(Path(path))


def compute_item_key(*, input_digest: str, params: dict[str, Any], mode: str, engine_fingerprint: Any) -> str:
    identity = {
        "input_sha256": input_digest,
        "params": params,
        "mode": mode,
        "engine_fingerprint": engine_fingerprint,
    }
    return hashlib.sha256(canonical_json(identity).encode("utf-8")).hexdigest()


def compute_batch_id(item_keys: Iterable[str], params: dict[str, Any]) -> str:
    identity = {"item_keys": list(item_keys), "params": params}
    return hashlib.sha256(canonical_json(identity).encode("utf-8")).hexdigest()


def artifact_sidecar_path(artifact_path: str | Path) -> Path:
    return Path(f"{artifact_path}.json")


def write_artifact_sidecar(artifact_path: str | Path, *, format_name: str) -> dict[str, Any]:
    path = Path(artifact_path)
    payload = {
        "path": str(path),
        "sha256": sha256_file(path),
        "bytes": path.stat().st_size,
        "format": format_name,
    }
    atomic_write_json(artifact_sidecar_path(path), payload)
    return payload


def artifact_is_valid(artifact: Any) -> bool:
    if not isinstance(artifact, dict) or not artifact.get("path"):
        return False
    path = Path(str(artifact["path"]))
    sidecar = artifact_sidecar_path(path)
    try:
        if not path.is_file() or path.stat().st_size != int(artifact["bytes"]):
            return False
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
        return (
            payload.get("path") == str(path)
            and payload.get("sha256") == artifact.get("sha256")
            and payload.get("sha256") == sha256_file(path)
            and int(payload.get("bytes", -1)) == path.stat().st_size
            and payload.get("format") == artifact.get("format")
        )
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False


class BatchStore:
    """A single atomically persisted batch manifest."""

    def __init__(self, path: Path, payload: dict[str, Any]):
        self.path = path
        self.data = payload

    @classmethod
    def default_path(cls, output_root: str | Path, batch_id: str) -> Path:
        return Path(output_root).expanduser().resolve() / ".layered-batch" / f"{batch_id}.json"

    @classmethod
    def open_or_create(
        cls,
        inputs: Iterable[str],
        *,
        output_root: str | Path,
        mode: str,
        params: dict[str, Any],
        engine_fingerprint: Any,
        max_attempts: int = 3,
        resume: bool = False,
        state_file: str | Path | None = None,
        identity_params: dict[str, Any] | None = None,
    ) -> "BatchStore":
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        identity = params if identity_params is None else identity_params
        source_list = list(inputs)
        keys: list[str] = []
        input_rows: list[tuple[str, str]] = []
        for source in source_list:
            digest = input_sha256(source)
            key = compute_item_key(
                input_digest=digest,
                params=identity,
                mode=mode,
                engine_fingerprint=engine_fingerprint,
            )
            keys.append(key)
            input_rows.append((source, digest))
        batch_id = compute_batch_id(keys, identity)
        output_path = Path(output_root).expanduser().resolve()
        path = Path(state_file).expanduser().resolve() if state_file else cls.default_path(output_path, batch_id)

        if state_file and path.exists():
            candidate = cls._load_manifest(path)
            if candidate.batch_id != batch_id:
                raise ValueError(f"batch_id mismatch for state file {path}: expected {batch_id}, found {candidate.batch_id}")
            if resume:
                candidate.data["params"] = params
                candidate._recover(max_attempts)
                candidate._write_latest()
                return candidate
        elif resume and not state_file:
            if path.exists():
                candidate = cls._load_manifest(path)
                if candidate.batch_id != batch_id:
                    raise ValueError(f"batch_id mismatch for batch manifest {path}: expected {batch_id}, found {candidate.batch_id}")
                candidate.data["params"] = params
                candidate._recover(max_attempts)
                candidate._write_latest()
                return candidate

            latest = path.parent / "latest.json"
            if latest.exists():
                pointer = cls._load_latest_pointer(latest)
                pointer_id = str(pointer["batch_id"])
                pointer_path = Path(pointer["state_file"]).expanduser().resolve() if pointer.get("state_file") else cls.default_path(output_path, pointer_id)
                candidate = cls._load_manifest(pointer_path)
                if candidate.batch_id != pointer_id:
                    raise ValueError(
                        f"latest.json batch_id mismatch for {pointer_path}: expected {pointer_id}, found {candidate.batch_id}"
                    )
                if pointer_id == batch_id:
                    candidate.data["params"] = params
                    candidate._recover(max_attempts)
                    candidate._write_latest()
                    return candidate
        items: list[dict[str, Any]] = [
            {
                "item_key": key,
                "input": source,
                "input_sha256": digest,
                "status": "QUEUED",
                "attempts": 0,
                "job_ids": [],
                "next_retry_at": None,
                "last_error": None,
                "retryable": False,
                "artifact": None,
                "started_at": None,
                "finished_at": None,
            }
            for key, (source, digest) in zip(keys, input_rows)
        ]
        payload = {
            "schema_version": SCHEMA_VERSION,
            "batch_id": batch_id,
            "revision": 0,
            "status": "QUEUED",
            "max_attempts": max_attempts,
            "params": params,
            "mode": mode,
            "engine_fingerprint": engine_fingerprint,
            "items": items,
            "created_at": utc_now(),
            "updated_at": utc_now(),
        }
        store = cls(path, payload)
        store.save()
        store._write_latest()
        return store

    @classmethod
    def _load_manifest(cls, path: str | Path) -> "BatchStore":
        manifest = Path(path).expanduser().resolve()
        try:
            return cls.load(manifest)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError(f"无法加载批量清单 {manifest}: {exc}") from exc

    @classmethod
    def _load_latest_pointer(cls, path: Path) -> dict[str, Any]:
        try:
            pointer = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError(f"无法加载批量清单指针 {path}: {exc}") from exc
        if not isinstance(pointer, dict) or not pointer.get("batch_id"):
            raise ValueError(f"批量清单指针无效: {path}")
        return pointer

    @classmethod
    def load(cls, path: str | Path) -> "BatchStore":
        manifest = Path(path).expanduser().resolve()
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"batch manifest must be a JSON object: {manifest}")
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise ValueError(f"unsupported batch schema: {payload.get('schema_version')}")
        return cls(manifest, payload)

    @property
    def batch_id(self) -> str:
        return str(self.data["batch_id"])

    @property
    def items(self) -> list[dict[str, Any]]:
        return list(self.data["items"])

    def _recover(self, max_attempts: int) -> None:
        self.data["max_attempts"] = max_attempts
        running = [item for item in self.data["items"] if item.get("status") == "RUNNING"]
        for item in running:
            item["status"] = "INTERRUPTED"
            item["finished_at"] = utc_now()
            item["last_error"] = "process interrupted while item was running"
            item["retryable"] = True
        if running:
            self.save()
        for item in self.data["items"]:
            status = item.get("status")
            if status == "INTERRUPTED" and int(item.get("attempts", 0)) < max_attempts:
                item["status"] = "QUEUED"
                item["finished_at"] = None
            elif status in {"FAILED", "RETRY_WAIT"} and item.get("retryable") and int(item.get("attempts", 0)) < max_attempts:
                item["status"] = "QUEUED"
                item["finished_at"] = None
            elif status in {"INTERRUPTED", "RETRY_WAIT"}:
                item["status"] = "FAILED"
            if status == "SUCCEEDED" and not artifact_is_valid(item.get("artifact")):
                item["status"] = "QUEUED" if int(item.get("attempts", 0)) < max_attempts else "FAILED"
                item["retryable"] = True
                item["last_error"] = "artifact missing or sidecar hash mismatch"
        self.data["status"] = self._aggregate_status()
        self.save()

    def _aggregate_status(self) -> str:
        states = {str(item.get("status")) for item in self.data["items"]}
        if not states:
            return "SUCCEEDED"
        if states <= {"SUCCEEDED", "CANCELLED"}:
            return "SUCCEEDED"
        if states & {"QUEUED", "RUNNING", "INTERRUPTED", "RETRY_WAIT"}:
            return "RUNNING"
        return "FAILED"

    def save(self) -> None:
        self.data["revision"] = int(self.data.get("revision", 0)) + 1
        self.data["updated_at"] = utc_now()
        atomic_write_json(self.path, self.data)

    def _write_latest(self) -> None:
        atomic_write_json(
            self.path.parent / "latest.json",
            {"batch_id": self.batch_id, "state_file": str(self.path), "updated_at": utc_now()},
        )

    def start_attempt(self, item_key: str, occurrence: int = 0) -> dict[str, Any]:
        item = self._item(item_key, occurrence)
        if item["status"] in TERMINAL_ITEM_STATES:
            raise ValueError(f"terminal batch item cannot start: {item['status']}")
        if int(item["attempts"]) >= int(self.data["max_attempts"]):
            raise ValueError("batch item retry limit reached")
        item["status"] = "RUNNING"
        item["attempts"] = int(item["attempts"]) + 1
        item["started_at"] = utc_now()
        item["finished_at"] = None
        item["next_retry_at"] = None
        item["last_error"] = None
        self.data["status"] = "RUNNING"
        self.save()
        self._write_latest()
        return item

    def mark_succeeded(self, item_key: str, job_id: str, artifact: dict[str, Any], occurrence: int = 0) -> None:
        item = self._item(item_key, occurrence)
        item["status"] = "SUCCEEDED"
        item["job_ids"].append(job_id)
        item["artifact"] = artifact
        item["finished_at"] = utc_now()
        item["last_error"] = None
        item["retryable"] = False
        item["next_retry_at"] = None
        self.data["status"] = self._aggregate_status()
        self.save()
        self._write_latest()

    def mark_failed(
        self,
        item_key: str,
        job_id: str | None,
        *,
        code: str,
        message: str,
        retryable: bool,
        occurrence: int = 0,
        retry_delay: float = 0.0,
    ) -> None:
        item = self._item(item_key, occurrence)
        if job_id:
            item["job_ids"].append(job_id)
        retry_pending = bool(retryable) and int(item["attempts"]) < int(self.data["max_attempts"])
        item["status"] = "RETRY_WAIT" if retry_pending else "FAILED"
        item["last_error"] = {"code": code, "message": message}
        item["retryable"] = bool(retryable)
        item["finished_at"] = utc_now()
        item["next_retry_at"] = (datetime.now(timezone.utc) + timedelta(seconds=max(0.0, retry_delay))).isoformat(timespec="seconds") if retry_pending else None
        self.data["status"] = self._aggregate_status()
        self.save()
        self._write_latest()

    def mark_interrupted(self, item_key: str, occurrence: int = 0) -> None:
        item = self._item(item_key, occurrence)
        item["status"] = "INTERRUPTED"
        item["last_error"] = {"code": "INTERRUPTED", "message": "keyboard interrupt"}
        item["retryable"] = True
        item["finished_at"] = utc_now()
        self.data["status"] = "RUNNING"
        self.save()
        self._write_latest()

    def _item(self, item_key: str, occurrence: int = 0) -> dict[str, Any]:
        matches = [item for item in self.data["items"] if item["item_key"] == item_key]
        if occurrence < 0 or occurrence >= len(matches):
            raise KeyError(item_key)
        return matches[occurrence]


__all__ = [
    "SCHEMA_VERSION",
    "BatchStore",
    "artifact_is_valid",
    "artifact_sidecar_path",
    "atomic_write_json",
    "compute_batch_id",
    "compute_item_key",
    "input_sha256",
    "lightweight_file_fingerprint",
    "lightweight_fingerprint",
    "write_artifact_sidecar",
]
