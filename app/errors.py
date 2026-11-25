"""Typed application errors that map onto stable API error codes."""
from __future__ import annotations

from typing import Any


class AppError(Exception):
    code = "APP_ERROR"
    status_code = 400

    def __init__(self, message: str, *, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            payload["details"] = self.details
        return {"error": payload}


class ValidationError(AppError):
    code = "VALIDATION_ERROR"
    status_code = 422


class UploadTooLarge(AppError):
    code = "UPLOAD_TOO_LARGE"
    status_code = 413


class UnsupportedImage(AppError):
    code = "UNSUPPORTED_IMAGE"
    status_code = 415


class InvalidImage(AppError):
    code = "INVALID_IMAGE"
    status_code = 400


class NotFound(AppError):
    code = "NOT_FOUND"
    status_code = 404


class ModelNotReady(AppError):
    code = "MODEL_NOT_READY"
    status_code = 409


class CapabilityUnavailable(AppError):
    """Optional path (TBLR / SAM / NF4 / block swap) requested without its deps."""

    code = "OPTIONAL_CAPABILITY_UNAVAILABLE"
    status_code = 409


class ModelLoadFailed(AppError):
    code = "MODEL_LOAD_FAILED"
    status_code = 503


class EngineRunFailed(AppError):
    code = "ENGINE_RUN_FAILED"
    status_code = 502


class JobNotEditable(AppError):
    code = "JOB_NOT_EDITABLE"
    status_code = 409


class LayerNameConflict(AppError):
    code = "LAYER_NAME_CONFLICT"
    status_code = 409


class ExportFailed(AppError):
    code = "EXPORT_FAILED"
    status_code = 500


class ExportVerificationFailed(AppError):
    code = "PSD_VERIFY_FAILED"
    status_code = 500


class DepthUnavailable(AppError):
    code = "DEPTH_UNAVAILABLE"
    status_code = 404
