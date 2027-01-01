"""HTTP API for the local Layered-Pro workbench."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
import os
import tempfile
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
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
    ARTIFACT_TTL_SECONDS,
    JOB_DIR,
    MAX_ARTIFACTS,
    MAX_IMAGE_DIM,
    MAX_IMAGE_PIXELS,
    MAX_UPLOAD_BYTES,
    MAX_UPLOADS,
    MIN_IMAGE_DIM,
    STATUS_LABEL,
    UPLOAD_DIR,
    UPLOAD_TTL_SECONDS,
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
job_manager = JobManager(JobRunner(registry, seethrough_adapter, marigold_adapter), work_root=JOB_DIR)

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
    created_at: float = field(default_factory=time.time)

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
    created_at: float = field(default_factory=time.time)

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
    resolution: Literal[512, 768, 1024, 1280] = 512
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


class JobBatchCreate(BaseModel):
    upload_ids: list[str] = Field(min_length=1, max_length=8)
    mode: Literal["demo", "seethrough"] = "demo"
    params: JobParams = Field(default_factory=JobParams)


class LayerPatch(BaseModel):
    name: str | None = None
    visible: bool | None = None
    group: str | None = None


class OrderRequest(BaseModel):
    ids: list[str]


class ExportRequest(BaseModel):
    format: Literal["png", "psd"]


class PngBatchRequest(BaseModel):
    scope: Literal["layers", "composite"] = "layers"
    include_hidden: bool = False


@dataclass
class ExportTask:
    """LAY-04：后台导出任务，进度只在内存；进程重启后视为中断。"""

    export_id: str
    job_id: str
    format: str
    status: str = "pending"
    progress: int = 0
    message: str = "等待开始"
    artifact: dict | None = None
    error: dict | None = None
    cancel_requested: bool = False

    def public(self) -> dict:
        return {
            "export_id": self.export_id,
            "job_id": self.job_id,
            "format": self.format,
            "status": self.status,
            "progress": self.progress,
            "message": self.message,
            "artifact": self.artifact,
            "error": self.error,
        }


_EXPORT_TASKS: dict[str, ExportTask] = {}
_EXPORT_LOCK = threading.Lock()
_EXPORT_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="layered-export")


# --------------------------------------------------------------------------- helpers
def _prune_state(now: float | None = None) -> None:
    """Drop expired / overflow uploads and artifacts, deleting their files too."""
    current = time.time() if now is None else float(now)
    removed_uploads: list[Path] = []
    removed_artifacts: list[Path] = []
    with _state_lock:
        for bucket, ttl, limit, removed in (
            (_uploads, UPLOAD_TTL_SECONDS, MAX_UPLOADS, removed_uploads),
            (_artifacts, ARTIFACT_TTL_SECONDS, MAX_ARTIFACTS, removed_artifacts),
        ):
            for key, record in list(bucket.items()):
                if current - record.created_at > ttl:
                    removed.append(record.path)
                    bucket.pop(key, None)
            overflow = len(bucket) - limit
            if overflow > 0:
                oldest = sorted(bucket.items(), key=lambda item: item[1].created_at)[:overflow]
                for key, record in oldest:
                    removed.append(record.path)
                    bucket.pop(key, None)
    for path in removed_uploads + removed_artifacts:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            pass


def startup_cleanup(now: float | None = None) -> dict:
    """LAY-02: remove cache files left behind by a previous process."""
    current = time.time() if now is None else float(now)
    _prune_state(current)
    removed = 0
    for directory, ttl in ((UPLOAD_DIR, UPLOAD_TTL_SECONDS), (ARTIFACT_DIR, ARTIFACT_TTL_SECONDS)):
        if not directory.is_dir():
            continue
        for path in directory.rglob("*"):
            try:
                if path.is_file() and current - path.stat().st_mtime > ttl:
                    path.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                continue
    for job_dir in sorted(JOB_DIR.glob("*")):
        if job_dir.is_dir() and not (job_dir / "job.json").is_file():
            for stale in job_dir.rglob("*"):
                try:
                    if stale.is_file() and current - stale.stat().st_mtime > UPLOAD_TTL_SECONDS:
                        stale.unlink(missing_ok=True)
                        removed += 1
                except OSError:
                    continue
    return {"removed": removed, "uploads": len(_uploads), "artifacts": len(_artifacts)}


def _lookup_upload(upload_id: str) -> UploadRecord:
    _prune_state()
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
    _prune_state()
    with _state_lock:
        _artifacts[record.id] = record
    with job.lock:
        job.artifacts.append(record.public())
    job_manager.persist(job)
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
    _prune_state()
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


@router.post("/jobs/batch", status_code=202)
def create_jobs_batch(body: JobBatchCreate) -> dict:
    """LAY-09：多图队列；JobManager 的有界 worker 串行消费，显存不随队列增长。"""
    jobs = []
    for upload_id in body.upload_ids:
        job = create_job(JobCreate(upload_id=upload_id, mode=body.mode, params=body.params))
        jobs.append(job)
    return {"jobs": jobs, "queued": len(jobs)}


@router.get("/jobs")
def list_jobs() -> dict:
    return {"jobs": job_manager.list_jobs()}


@router.get("/tasks")
def list_tasks(
    offset: int = 0,
    limit: int = 50,
    status: str | None = None,
    q: str | None = None,
) -> dict:
    """FAM-02：统一任务列表，分页/状态/关键词筛选。"""
    if offset < 0 or limit <= 0:
        raise ValidationError("offset 必须 >= 0 且 limit > 0")
    return job_manager.list_page(offset=offset, limit=limit, status=status, query=q)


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
    if body.name is None and body.visible is None and body.group is None:
        raise ValidationError("至少提供 name、visible 或 group")
    layer = job_manager.patch_layer(
        job_id, layer_id, name=body.name, visible=body.visible, group=body.group
    )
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


def _export_suffix(fmt: str) -> str:
    """把导出格式映射为固定的落盘后缀；请求值只用于比对，绝不直接拼进文件路径（CWE-22）。"""
    if fmt == "png":
        return "png"
    if fmt == "psd":
        return "psd"
    raise ValidationError(f"不支持的导出格式: {fmt}")


def _perform_export(job, fmt: str, progress=None) -> dict:
    """同步执行一次导出；progress(percent, message) 供后台任务回报。"""
    report = progress or (lambda percent, message: None)
    with job.lock:
        layers = copy.deepcopy(job.layers)
        canvas_size = (int(job.canvas_size[0]), int(job.canvas_size[1]))
        demo = bool(job.demo)
    artifact_dir = ARTIFACT_DIR / job.id
    artifact_dir.mkdir(parents=True, exist_ok=True)
    prefix = "DEMO_" if demo else ""
    unique = uuid.uuid4().hex
    suffix = _export_suffix(fmt)
    filename = f"{prefix}layered_{job.id}_{unique}.{suffix}"
    path = artifact_dir / filename
    fd, raw_tmp = tempfile.mkstemp(prefix=f".{filename}.", suffix=".tmp", dir=artifact_dir)
    os.close(fd)
    tmp = Path(raw_tmp)
    report(15, "已快照图层")
    try:
        if fmt == "png":
            image = composite_layers(layers, canvas_size)
            if demo:
                image = stamp_demo(image)
            image.save(tmp, "PNG")
            report(55, "PNG 已写出")
            _validate_export_png(tmp)
            verification = None
            content_type = "image/png"
        else:
            report(45, "正在写出 PSD")
            export_psd(tmp, layers, canvas_size)
            report(75, "PSD 已写出，正在 reopen 验证")
            verification = verify_psd(tmp, layers, canvas_size)
            if not verification.get("ok"):
                raise ExportVerificationFailed(
                    "PSD 已写出但 reopen 结构或像素断言失败",
                    details={"verification": verification},
                )
            content_type = "image/vnd.adobe.photoshop"
        os.replace(tmp, path)
        report(95, "正在登记产物")
        record = _register_artifact(job, path, filename, content_type, fmt, verification)
        report(100, "导出完成")
        return record.public()
    finally:
        # Only this attempt's temporary file is ever removed.
        tmp.unlink(missing_ok=True)


@router.post("/jobs/{job_id}/export")
def export_job(job_id: str, body: ExportRequest) -> dict:
    """兼容同步导出；大图/PSD 的前端应改用 /exports 后台任务。"""
    job = job_manager.require_success(job_id)
    return {"artifact": _perform_export(job, body.format)}


def _run_export_task(task: ExportTask, job) -> None:
    def progress(percent: int, message: str) -> None:
        with _EXPORT_LOCK:
            task.progress = max(task.progress, min(99, int(percent)))
            task.message = message

    try:
        with _EXPORT_LOCK:
            if task.cancel_requested:
                task.status = "canceled"
                task.message = "已取消"
                return
            task.status = "running"
            task.progress = 5
            task.message = "开始导出"
        artifact = _perform_export(job, task.format, progress)
        with _EXPORT_LOCK:
            if task.cancel_requested:
                task.status = "canceled"
                task.message = "已取消（产物已生成但不再标记为可用）"
                return
            task.artifact = artifact
            task.status = "done"
            task.progress = 100
            task.message = "导出完成"
    except Exception as exc:  # noqa: BLE001 - 后台边界必须回报可读错误
        with _EXPORT_LOCK:
            if task.cancel_requested:
                task.status = "canceled"
                task.message = "已取消"
            else:
                task.status = "error"
                task.error = {"code": type(exc).__name__, "message": str(exc)}
                task.message = str(exc)


@router.post("/jobs/{job_id}/export/pngs")
def export_png_batch(job_id: str, body: PngBatchRequest) -> Response:
    """LAY-05：单层 PNG 或合成 PNG 的批量 ZIP 导出。"""
    job = job_manager.require_success(job_id)
    with job.lock:
        layers = [copy.deepcopy(layer) for layer in job.layers]
        canvas_size = (int(job.canvas_size[0]), int(job.canvas_size[1]))
        demo = bool(job.demo)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        if body.scope == "layers":
            visible = [layer for layer in sorted(layers, key=lambda item: item.order)
                       if body.include_hidden or layer.visible]
            if not visible:
                raise ValidationError("没有可导出的可见图层")
            for index, layer in enumerate(visible):
                arcname = f"{index:02d}_{safe_filename(layer.name)}.png"
                archive.write(layer.path, arcname=arcname)
        else:
            image = composite_layers(layers, canvas_size, include_hidden=body.include_hidden)
            if demo:
                image = stamp_demo(image)
            tmp = io.BytesIO()
            image.save(tmp, "PNG")
            archive.writestr("composite.png", tmp.getvalue())
    filename = f"{'DEMO_' if demo else ''}layered_{job.id}_{body.scope}.zip"
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return Response(content=buffer.getvalue(), media_type="application/zip", headers=headers)


@router.post("/jobs/{job_id}/exports", status_code=202)
def create_export_task(job_id: str, body: ExportRequest) -> dict:
    job = job_manager.require_success(job_id)
    task = ExportTask(export_id=uuid.uuid4().hex[:12], job_id=job_id, format=body.format)
    with _EXPORT_LOCK:
        _EXPORT_TASKS[task.export_id] = task
    _EXPORT_POOL.submit(_run_export_task, task, job)
    return task.public()


@router.get("/exports/{export_id}")
def get_export_task(export_id: str) -> dict:
    with _EXPORT_LOCK:
        task = _EXPORT_TASKS.get(export_id)
    if task is None:
        raise NotFound(f"导出任务不存在: {export_id}")
    return task.public()


@router.post("/exports/{export_id}/cancel")
def cancel_export_task(export_id: str) -> dict:
    with _EXPORT_LOCK:
        task = _EXPORT_TASKS.get(export_id)
        if task is None:
            raise NotFound(f"导出任务不存在: {export_id}")
        if task.status in {"done", "error", "canceled"}:
            return task.public()
        task.cancel_requested = True
        task.status = "canceled"
        task.message = "已取消"
        return task.public()


@router.get("/artifacts/{artifact_id}")
def artifact_file(artifact_id: str) -> FileResponse:
    _prune_state()
    with _state_lock:
        record = _artifacts.get(artifact_id)
    if record is None:
        raise NotFound(f"产物不存在: {artifact_id}")
    media_type = "image/vnd.adobe.photoshop" if record.content_type == "image/vnd.adobe.photoshop" else record.content_type
    return FileResponse(record.path, media_type=media_type, filename=record.filename)
