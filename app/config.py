"""Application configuration and paths.

All paths are resolved once at import time.  Tests override the workspace with
the ``LAYERED_WORKSPACE`` environment variable before importing the app.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

APP_NAME = "Layered-Compact"
APP_VERSION = "0.1.0"
STATUS_LABEL = "CODE_READY_MODEL_UNTESTED"

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.environ.get("LAYERED_CONFIG", ROOT / "config" / "models.yaml")).resolve()
WORKSPACE = Path(os.environ.get("LAYERED_WORKSPACE", ROOT / "workspace")).resolve()
UPLOAD_DIR = WORKSPACE / "uploads"
ARTIFACT_DIR = WORKSPACE / "artifacts"
JOB_DIR = WORKSPACE / "jobs"

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MIN_IMAGE_DIM = 64
MAX_IMAGE_DIM = 4096
MAX_IMAGE_PIXELS = 16_000_000

# LAY-02: uploads/artifacts are a bounded cache, not an unbounded directory.
UPLOAD_TTL_SECONDS = int(os.environ.get("LAYERED_UPLOAD_TTL_SECONDS", 24 * 3600))
MAX_UPLOADS = int(os.environ.get("LAYERED_MAX_UPLOADS", 200))
ARTIFACT_TTL_SECONDS = int(os.environ.get("LAYERED_ARTIFACT_TTL_SECONDS", 24 * 3600))
MAX_ARTIFACTS = int(os.environ.get("LAYERED_MAX_ARTIFACTS", 500))

ALLOWED_FORMATS = {"PNG", "JPEG"}
ALLOWED_SUFFIXES = {".png", ".jpg", ".jpeg"}


def ensure_dirs() -> None:
    for path in (WORKSPACE, UPLOAD_DIR, ARTIFACT_DIR, JOB_DIR):
        path.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def models_config() -> dict[str, Any]:
    with CONFIG_PATH.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise RuntimeError(f"invalid models config: {CONFIG_PATH}")
    return data


def env_path(name: str | None) -> Path | None:
    """Return a resolved path from an environment variable, if set."""
    if not name:
        return None
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


def configured_path(spec: dict[str, Any], default_relative: str) -> Path:
    explicit = env_path(spec.get("env"))
    if explicit is not None:
        return explicit
    return (ROOT / default_relative).resolve()
