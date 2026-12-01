"""HTTP API for the local Layered-Compact workbench."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
import os
import tempfile
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import FileResponse, Response
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field

from app.adapters.marigold import MarigoldAdapter
from app.adapters.seethrough import SeeThroughAdapter
from app.config import (
    ALLOWED_FORMATS,
    APP_NAME,
    APP_VERSION,
    ARTIFACT_DIR,
    JOB_DIR,
    MAX_IMAGE_DIM,
    MAX_IMAGE_PIXELS,
    MAX_UPLOAD_BYTES,
    MIN_IMAGE_DIM,
    STATUS_LABEL,
    UPLOAD_DIR,
    WORKSPACE,
    ensure_dirs,
)
from app.errors import (
    CapabilityUnavailable,
    DepthUnavailable,
    ExportVerificationFailed,
    InvalidImage,
    ModelNotReady,
    NotFound,
    UnsupportedImage,
    UploadTooLarge,
    ValidationError,
)
from app.models_registry import ModelRegistry
from app.pipeline.demo import NOTICE as DEMO_NOTICE
from app.pipeline.jobs import JobManager
from app.pipeline.layers import (
    Layer,
    composite_layers,
    render_depth_preview,
    safe_filename,
    stamp_demo,
)
from app.pipeline.psd_export import export_psd, verify_psd
from app.pipeline.runner import JobRunner

ensure_dirs()
registry = ModelRegistry()
seethrough_adapter = SeeThroughAdapter(registry)
marigold_adapter = MarigoldAdapter(registry)
job_manager = JobManager(JobRunner(registry, seethrough_adapter, marigold_adapter))

router = APIRouter(prefix="/api")
_state_lock = threading.RLock()
_uploads: dict[str, "UploadRecord"] = {}
_artifacts: dict[str, "ArtifactRecord"] = {}


@dataclass
class UploadRecord:
    id: str
    path: Path
    width: int
    height: int
    format: str
    bytes: int
    sha256: str
    role: str
    original_name: str

    def public(self) -> dict:
        return {
            "upload_id": self.id,
            "role": self.role,
            "width": self.width,
            "height": self.height,
            "format": self.format,
            "bytes": self.bytes,
            "sha256": self.sha256,
            "original_name": self.original_name,
            "url": f"/api/uploads/{self.id}/image",
        }


@dataclass
class ArtifactRecord:
    id: str
    path: Path
    filename: str
    content_type: str
    bytes: int
    job_id: str
    format: str
    verification: dict | None = None

    def public(self) -> dict:
        return {
            "artifact_id": self.id,
            "filename": self.filename,
            "content_type": self.content_type,
            "bytes": self.bytes,
            "format": self.format,
            "job_id": self.job_id,
            "url": f"/api/artifacts/{self.id}",
            "verification": self.verification,
        }


# --------------------------------------------------------------------------- schemas
class JobParams(BaseModel):
    resolution: Literal[512, 768, 1024, 1280] = 1280
    steps: int = Field(30, ge=10, le=60)
    seed: int = Field(42, ge=0, le=2_147_483_647)
    low_vram_mode: Literal["bf16", "group_offload", "nf4", "blockswap"] = "bf16"
    group_offload: bool = False
    depth_resolution: Literal[640, 720, 768] = 768
    tblr_split: bool = True
    tag_preset: Literal["v3-23", "v2-19"] = "v3-23"
    timeout_s: int = Field(900, ge=60, le=3600)


class JobCreate(BaseModel):
    upload_id: str
    mode: Literal["demo", "seethrough"]
    reference_upload_id: str | None = None
    params: JobParams = Field(default_factory=JobParams)


class LayerPatch(BaseModel):
    name: str | None = None
    visible: bool | None = None


class OrderRequest(BaseModel):
    ids: list[str]


class ExportRequest(BaseModel):
    format: Literal["png", "psd"]


# --------------------------------------------------------------------------- helpers
def _lookup_upload(upload_id: str) -> UploadRecord:
    with _state_lock:
        record = _uploads.get(upload_id)
    if record is None:
        raise NotFound(f"上传文件不存在: {upload_id}")
    return record


def _layer_url(job_id: str, layer: Layer) -> str:
    return f"/api/jobs/{job_id}/layers/{layer.id}/png"


def _layers_payload(job) -> dict:
    return {
        "job_id": job.id,
        "canvas": {"width": job.canvas_size[0], "height": job.canvas_size[1]},
        "engine": job.engine,
        "demo": job.demo,
        "demo_notice": job.note if job.demo else None,
        "layers_version": job.layers_version,
        "layers": [layer.public(_layer_url(job.id, layer)) for layer in sorted(job.layers, key=lambda item: item.order)],
    }


def _register_artifact(
    job,
    path: Path,
    filename: str,
    content_type: str,
    format_name: str,
    verification: dict | None,
) -> ArtifactRecord:
    record = ArtifactRecord(
        id=uuid.uuid4().hex[:12],
        path=path,
        filename=filename,
        content_type=content_type,
        bytes=path.stat().st_size,
        job_id=job.id,
        format=format_name,
        verification=verification,
    )
    with _state_lock:
        _artifacts[record.id] = record
    with job.lock:
        job.artifacts.append(record.public())
    return record


def _detect_format(content: bytes) -> str | None:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if content.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    return None


def _validate_image(content: bytes) -> tuple[Image.Image, str, int, int]:
    fmt = _detect_format(content)
    if fmt is None:
        raise UnsupportedImage("仅支持 PNG/JPEG；文件头不是 PNG 或 JPEG")
    try:
        probe = Image.open(io.BytesIO(content))
        probe.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise InvalidImage(f"图片无法解析: {exc}") from exc
    try:
        image = Image.open(io.BytesIO(content))
        image.load()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise InvalidImage(f"图片损坏或截断: {exc}") from exc
    if image.format not in ALLOWED_FORMATS:
        raise UnsupportedImage(f"不支持的图片格式: {image.format}")
    if fmt == "JPEG":
        image = ImageOps.exif_transpose(image).convert("RGB").convert("RGBA")
    else:
        image = image.convert("RGBA")
    width, height = image.size
    if width < MIN_IMAGE_DIM or height < MIN_IMAGE_DIM:
        raise InvalidImage(f"图片过小: {width}x{height}，最小 {MIN_IMAGE_DIM}px")
    if width > MAX_IMAGE_DIM or height > MAX_IMAGE_DIM:
        raise InvalidImage(f"图片过大: {width}x{height}，单边最大 {MAX_IMAGE_DIM}px")
    if width * height > MAX_IMAGE_PIXELS:
        raise InvalidImage(f"像素数超限: {width * height}，最大 {MAX_IMAGE_PIXELS}")
    return image, fmt, width, height


# --------------------------------------------------------------------------- routes
@router.get("/health")
def health() -> dict:
    model_states = {model_id: registry.state(model_id) for model_id in registry.models}
    model_states["demo"] = registry.state("demo")
    return {
        "status": "ok",
        "app": APP_NAME,
        "version": APP_VERSION,
        "mode": STATUS_LABEL,
        "workspace": str(WORKSPACE),
        "models": model_states,
        "demo": "READY",
        "demo_notice": DEMO_NOTICE,
    }


@router.get("/models")
def models() -> dict:
    payload = registry.models_payload()
    payload["demo"]["notice"] = DEMO_NOTICE
    return payload


@router.post("/models/{model_id}/load")
def load_model(model_id: str) -> dict:
    result = registry.load(model_id)
    if model_id == "seethrough":
        seethrough_adapter.state = result["state"]
    if model_id == "marigold":
        marigold_adapter.state = result["state"]
    return result


@router.post("/system/unload")
def unload_models() -> dict:
    states = registry.unload_all()
    released_seethrough = seethrough_adapter.unload()
    released_marigold = marigold_adapter.unload()
    return {
        "released": True,
        "states": states,
        "adapters": {"seethrough": released_seethrough, "marigold": released_marigold},
        "note": "真实引擎以子进程运行，本接口释放进程内缓存；下一次任务会重新预检。",
    }


@router.get("/system/status")
def system_status() -> dict:
    gpu: dict
    if importlib.util.find_spec("torch") is None:
        gpu = {"available": False, "reason": "torch 未安装（首版未安装 torch，不伪造 GPU 信息）"}
    else:
        try:
            import torch  # type: ignore

            if torch.cuda.is_available():
                device = torch.cuda.current_device()
                props = torch.cuda.get_device_properties(device)
                free, total = torch.cuda.mem_get_info(device)
                gpu = {
                    "available": True,
                    "name": props.name,
                    "total_gb": round(total / (1024 ** 3), 2),
                    "free_gb": round(free / (1024 ** 3), 2),
                }
            else:
                gpu = {"available": False, "reason": "torch 已安装但 CUDA 不可用"}
        except Exception as exc:  # noqa: BLE001
            gpu = {"available": False, "reason": f"torch 探测失败: {exc}"}
    with _state_lock:
        upload_count = len(_uploads)
        artifact_count = len(_artifacts)
    return {
        "app": APP_NAME,
        "version": APP_VERSION,
        "mode": STATUS_LABEL,
        "workspace": str(WORKSPACE),
        "gpu": gpu,
        "jobs": len(job_manager.list_jobs()),
        "uploads": upload_count,
        "artifacts": artifact_count,
        "models": {model_id: registry.state(model_id) for model_id in registry.models},
    }


@router.post("/uploads", status_code=201)
async def upload_image(
    file: UploadFile = File(...),
    role: Literal["source", "reference"] = Form("source"),
) -> dict:
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise UploadTooLarge(f"文件超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB")
    image, fmt, width, height = _validate_image(content)
    upload_id = uuid.uuid4().hex[:12]
    path = UPLOAD_DIR / f"{upload_id}.png"
    image.save(path, "PNG")
    record = UploadRecord(
        id=upload_id,
        path=path,
        width=width,
        height=height,
        format=fmt,
        bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        role=role,
        original_name=file.filename or "upload",
    )
    with _state_lock:
        _uploads[upload_id] = record
    return record.public()


@router.get("/uploads/{upload_id}/image")
def upload_image_file(upload_id: str) -> FileResponse:
    record = _lookup_upload(upload_id)
    return FileResponse(record.path, media_type="image/png", filename=f"{upload_id}.png")


def _requested_capabilities(params: JobParams) -> list[str]:
    requested: list[str] = []
    if params.low_vram_mode in ("nf4", "blockswap"):
        requested.append(params.low_vram_mode)
    if params.tblr_split:
        requested.append("tblr_split")
    return requested


@router.post("/jobs", status_code=202)
def create_job(body: JobCreate) -> dict:
    source = _lookup_upload(body.upload_id)
    if source.role != "source":
        raise ValidationError("upload_id 必须是 source 角色的图片")
    reference = _lookup_upload(body.reference_upload_id) if body.reference_upload_id else None
    if reference is not None and reference.role != "reference":
        raise ValidationError("reference_upload_id 必须是 reference 角色的图片")
    if body.mode == "seethrough":
        state = registry.state("seethrough")
        if state != "READY":
            raise ModelNotReady(
                "See-Through 未就绪：官方仓库或权重缺失，拒绝静默假拆层",
                details={"model_id": "seethrough", "missing": registry.preflight("seethrough").get("missing", [])},
            )
        caps = {item["key"]: item for item in registry.preflight("seethrough").get("optional", [])}
        requested = _requested_capabilities(body.params)
        blocked = [caps[key] for key in requested if key in caps and not caps[key]["available"]]
        if blocked:
            labels = "、".join(item["label"] for item in blocked)
            raise CapabilityUnavailable(
                f"可选能力未就绪：{labels}；核心 See-Through 不受影响，但本次参数组合不会启动",
                details={"requested": requested, "blocked": blocked},
            )
    params = body.params.model_dump()
    job = job_manager.submit(
        mode=body.mode,
        image_path=source.path,
        reference_path=reference.path if reference else None,
        canvas_size=(source.width, source.height),
        work_root=JOB_DIR,
        params=params,
    )
    payload = job.to_dict()
    payload["upload"] = source.public()
    payload["reference"] = reference.public() if reference else None
    return payload


@router.get("/jobs")
def list_jobs() -> dict:
    return {"jobs": job_manager.list_jobs()}


@router.get("/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    job = job_manager.get(job_id)
    return job.to_dict()


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict:
    job = job_manager.cancel(job_id)
    return job.to_dict()


@router.get("/jobs/{job_id}/layers")
def get_layers(job_id: str) -> dict:
    job = job_manager.require_success(job_id)
    payload = _layers_payload(job)
    if job.demo:
        payload["demo_notice"] = job.note or DEMO_NOTICE
    return payload


@router.patch("/jobs/{job_id}/layers/{layer_id}")
def patch_layer(job_id: str, layer_id: str, body: LayerPatch) -> dict:
    if body.name is None and body.visible is None:
        raise ValidationError("至少提供 name 或 visible")
    layer = job_manager.patch_layer(job_id, layer_id, name=body.name, visible=body.visible)
    job = job_manager.get(job_id)
    return {"layer": layer.public(_layer_url(job.id, layer)), "layers_version": job.layers_version}


@router.put("/jobs/{job_id}/layers/order")
def put_order(job_id: str, body: OrderRequest) -> dict:
    job_manager.reorder(job_id, body.ids)
    job = job_manager.get(job_id)
    return _layers_payload(job)


@router.get("/jobs/{job_id}/layers/{layer_id}/png")
def layer_png(job_id: str, layer_id: str) -> FileResponse:
    job = job_manager.require_success(job_id)
    layer = next((item for item in job.layers if item.id == layer_id), None)
    if layer is None:
        raise NotFound(f"图层不存在: {layer_id}")
    filename = f"{layer.order:02d}_{safe_filename(layer.name)}.png"
    return FileResponse(layer.path, media_type="image/png", filename=filename)


@router.get("/jobs/{job_id}/composite.png")
def composite_png(job_id: str, include_hidden: bool = False) -> Response:
    job = job_manager.require_success(job_id)
    image = composite_layers(job.layers, job.canvas_size, include_hidden=include_hidden)
    if job.demo:
        image = stamp_demo(image)
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    headers = {"Cache-Control": "no-store"}
    if job.demo:
        headers["X-Layered-Demo"] = "true"
    return Response(content=buffer.getvalue(), media_type="image/png", headers=headers)


@router.get("/jobs/{job_id}/depth.png")
def depth_png(job_id: str) -> Response:
    job = job_manager.require_success(job_id)
    image = render_depth_preview(job.layers, job.canvas_size)
    if image is None:
        raise DepthUnavailable("当前任务没有深度数据")
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    headers = {"Cache-Control": "no-store"}
    if job.demo:
        headers["X-Layered-Demo"] = "true"
    return Response(content=buffer.getvalue(), media_type="image/png", headers=headers)


@router.post("/jobs/{job_id}/sort-by-depth")
def sort_by_depth(job_id: str) -> dict:
    job_manager.sort_by_depth(job_id)
    job = job_manager.get(job_id)
    return _layers_payload(job)


def _validate_export_png(path: Path) -> None:
    try:
        with Image.open(path) as image:
            if image.format != "PNG":
                raise ValueError("export is not PNG")
            image.verify()
        with Image.open(path) as image:
            image.load()
    except Exception as exc:  # noqa: BLE001 - export boundary
        raise ExportVerificationFailed(
            "PNG 导出校验失败",
            details={"error": f"{type(exc).__name__}: {exc}"},
        ) from exc


@router.post("/jobs/{job_id}/export")
def export_job(job_id: str, body: ExportRequest) -> dict:
    job = job_manager.require_success(job_id)
    # Snapshot under the same lock used by layer edits; file I/O happens outside it.
    with job.lock:
        layers = copy.deepcopy(job.layers)
        canvas_size = (int(job.canvas_size[0]), int(job.canvas_size[1]))
        demo = bool(job.demo)
    artifact_dir = ARTIFACT_DIR / job.id
    artifact_dir.mkdir(parents=True, exist_ok=True)
    prefix = "DEMO_" if demo else ""
    unique = uuid.uuid4().hex
    filename = f"{prefix}layered_{job.id}_{unique}.{body.format}"
    path = artifact_dir / filename
    fd, raw_tmp = tempfile.mkstemp(prefix=f".{filename}.", suffix=".tmp", dir=artifact_dir)
    os.close(fd)
    tmp = Path(raw_tmp)
    try:
        if body.format == "png":
            image = composite_layers(layers, canvas_size)
            if demo:
                image = stamp_demo(image)
            image.save(tmp, "PNG")
            _validate_export_png(tmp)
            verification = None
            content_type = "image/png"
        else:
            export_psd(tmp, layers, canvas_size)
            verification = verify_psd(tmp, layers, canvas_size)
            if not verification.get("ok"):
                raise ExportVerificationFailed(
                    "PSD 已写出但 reopen 结构或像素断言失败",
                    details={"verification": verification},
                )
            content_type = "image/vnd.adobe.photoshop"
        os.replace(tmp, path)
        record = _register_artifact(job, path, filename, content_type, body.format, verification)
        return {"artifact": record.public()}
    finally:
        # Only this attempt's temporary file is ever removed.
        tmp.unlink(missing_ok=True)


@router.get("/artifacts/{artifact_id}")
def artifact_file(artifact_id: str) -> FileResponse:
    with _state_lock:
        record = _artifacts.get(artifact_id)
    if record is None:
        raise NotFound(f"产物不存在: {artifact_id}")
    media_type = "image/vnd.adobe.photoshop" if record.content_type == "image/vnd.adobe.photoshop" else record.content_type
    return FileResponse(record.path, media_type=media_type, filename=record.filename)
