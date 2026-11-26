#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 ReSerendipity
# SPDX-License-Identifier: Apache-2.0
"""CLI 直调 service 层：复用 Web 后端的 ModelRegistry / adapters / JobManager。

设计纪律：
- 不复制引擎逻辑，直接构造与 ``app.api`` 相同的对象图；产物落固定 ``results/``；
- 每命令独立进程 → ``JobManager`` 进程内，长任务须 CLI 侧同步等待；
- 抛 ``app.errors.AppError`` 由 CLI 层统一收口为 Result + 语义退出码；
- 不依赖 FastAPI / uvicorn（只 import 纯 Python 模块）。
"""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageOps

from app.adapters.marigold import MarigoldAdapter
from app.adapters.seethrough import SeeThroughAdapter
from app.config import (
    ALLOWED_SUFFIXES,
    APP_VERSION,
    CONFIG_PATH,
    MAX_IMAGE_DIM,
    MAX_IMAGE_PIXELS,
    MAX_UPLOAD_BYTES,
    MIN_IMAGE_DIM,
    ROOT,
    STATUS_LABEL,
    WORKSPACE,
    models_config,
)
from app.errors import AppError, NotFound, UploadTooLarge, ValidationError
from app.models_registry import ModelRegistry
from app.pipeline.jobs import Job, JobManager
from app.pipeline.layers import (
    composite_layers,
    render_depth_preview,
    safe_filename,
    stamp_demo,
)
from app.pipeline.psd_export import export_psd, verify_psd
from app.pipeline.runner import JobRunner

RESULTS_DIR = Path(os.environ.get("LAYERED_CLI_RESULTS", ROOT / "results")).resolve()
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg"}

ProgressCb = Callable[[str, float], None]


def _components() -> tuple[ModelRegistry, SeeThroughAdapter, MarigoldAdapter, JobManager]:
    registry = ModelRegistry()
    seethrough = SeeThroughAdapter(registry)
    marigold = MarigoldAdapter(registry)
    manager = JobManager(JobRunner(registry, seethrough, marigold))
    return registry, seethrough, marigold, manager


def _shutdown(manager: JobManager) -> None:
    manager.shutdown(wait=False)


# ------------------------------------------------------------------ 数据类
def models_list() -> dict[str, Any]:
    registry, _, _, manager = _components()
    try:
        payload = registry.models_payload()
        return {"models": payload["models"], "demo": payload["demo"], "engine": payload["engine"]}
    finally:
        _shutdown(manager)


def models_show(model_id: str) -> dict[str, Any]:
    registry, _, _, manager = _components()
    try:
        payload = {item["id"]: item for item in registry.models_payload()["models"]}
        if model_id == "demo":
            return {"model": registry.models_payload()["demo"]}
        if model_id not in payload:
            raise NotFound(f"未知模型: {model_id}")
        return {"model": payload[model_id]}
    finally:
        _shutdown(manager)


def presets() -> dict[str, Any]:
    config = models_config()
    seethrough = config.get("models", {}).get("seethrough", {})
    return {"presets": seethrough.get("presets", {}), "notes": seethrough.get("notes", [])}


def engines() -> dict[str, Any]:
    registry, _, _, manager = _components()
    try:
        items = []
        for model_id in registry.models:
            spec = registry.models[model_id]
            items.append(
                {
                    "id": model_id,
                    "role": spec.get("role"),
                    "state": registry.state(model_id),
                    "code_url": spec.get("code_url"),
                }
            )
        items.append({"id": "demo", "role": "demo_only", "state": registry.state("demo"), "code_url": None})
        return {"engines": items}
    finally:
        _shutdown(manager)


def model_load(model_id: str) -> dict[str, Any]:
    registry, seethrough, marigold, manager = _components()
    try:
        result = registry.load(model_id)
        if model_id == "seethrough":
            seethrough.state = result["state"]
        if model_id == "marigold":
            # MarigoldAdapter 未在类体声明 state（与 app/api.py 同构），动态属性用 setattr 避免 mypy 误报
            setattr(marigold, "state", result["state"])
        return result
    finally:
        _shutdown(manager)


def model_unload() -> dict[str, Any]:
    registry, seethrough, marigold, manager = _components()
    try:
        states = registry.unload_all()
        return {
            "released": True,
            "states": states,
            "adapters": {"seethrough": seethrough.unload(), "marigold": marigold.unload()},
            "note": "真实引擎以子进程运行，本命令释放进程内缓存；下一次任务会重新预检。",
        }
    finally:
        _shutdown(manager)


# ------------------------------------------------------------------ 系统
def system_status() -> dict[str, Any]:
    registry, _, _, manager = _components()
    try:
        gpu: dict[str, Any]
        try:
            import importlib.util

            if importlib.util.find_spec("torch") is None:
                gpu = {"available": False, "reason": "torch 未安装"}
            else:
                import torch  # type: ignore

                if torch.cuda.is_available():
                    device = torch.cuda.current_device()
                    props = torch.cuda.get_device_properties(device)
                    free, total = torch.cuda.mem_get_info(device)
                    gpu = {
                        "available": True,
                        "name": props.name,
                        "total_gb": round(total / (1024**3), 2),
                        "free_gb": round(free / (1024**3), 2),
                    }
                else:
                    gpu = {"available": False, "reason": "torch 已安装但 CUDA 不可用"}
        except Exception as exc:  # noqa: BLE001
            gpu = {"available": False, "reason": f"torch 探测失败: {exc}"}
        return {
            "app": "Layered-Compact",
            "version": APP_VERSION,
            "mode": STATUS_LABEL,
            "workspace": str(WORKSPACE),
            "gpu": gpu,
            "models": {mid: registry.state(mid) for mid in registry.models},
        }
    finally:
        _shutdown(manager)


def system_health() -> dict[str, Any]:
    registry, _, _, manager = _components()
    try:
        states = {mid: registry.state(mid) for mid in registry.models}
        states["demo"] = registry.state("demo")
        return {"status": "ok", "app": "Layered-Compact", "version": APP_VERSION, "mode": STATUS_LABEL, "models": states}
    finally:
        _shutdown(manager)


def system_config() -> dict[str, Any]:
    """返回配置摘要；递归脱敏，密钥/token 不进 JSON。"""
    config = models_config()

    def redact(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                k: ("***REDACTED***" if any(t in k.lower() for t in ("key", "token", "secret", "password")) else redact(v))
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [redact(v) for v in value]
        return value

    return {"config_path": str(CONFIG_PATH), "project": redact(config.get("project", {})), "model_ids": list(config.get("models", {}))}


def download_list() -> dict[str, Any]:
    """列出权重下载地址与本地状态（不实际下载）。"""
    registry, _, _, manager = _components()
    try:
        items = []
        for entry in registry.models_payload()["models"]:
            for weight in entry["weights"]:
                items.append(
                    {
                        "model": entry["id"],
                        "key": weight["key"],
                        "repo": weight["repo"],
                        "size_gb": weight["size_gb"],
                        "present": weight["present"],
                        "path": weight["path"],
                        "download_hint": weight["download_hint"],
                    }
                )
        return {"weights": items, "note": "权重需用户自行下载并接受上游许可；CLI 不代下载。"}
    finally:
        _shutdown(manager)


# ------------------------------------------------------------------ 上传
def _validate_source(path: Path) -> tuple[Path, int, int]:
    if not path.is_file():
        raise ValidationError(f"输入文件不存在: {path}")
    if path.suffix.lower() not in ALLOWED_SUFFIXES:
        raise ValidationError(f"不支持的图片格式: {path.suffix}")
    content = path.read_bytes()
    if len(content) > MAX_UPLOAD_BYTES:
        raise UploadTooLarge(f"文件超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB")
    try:
        image = Image.open(path)
        image.load()
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(f"图片无法解析: {exc}") from exc
    if image.format not in {"PNG", "JPEG"}:
        raise ValidationError(f"不支持的图片格式: {image.format}")
    rgba = ImageOps.exif_transpose(image).convert("RGB").convert("RGBA") if image.format == "JPEG" else image.convert("RGBA")
    width, height = rgba.size
    if width < MIN_IMAGE_DIM or height < MIN_IMAGE_DIM:
        raise ValidationError(f"图片过小: {width}x{height}，最小 {MIN_IMAGE_DIM}px")
    if width > MAX_IMAGE_DIM or height > MAX_IMAGE_DIM:
        raise ValidationError(f"图片过大: {width}x{height}，单边最大 {MAX_IMAGE_DIM}px")
    if width * height > MAX_IMAGE_PIXELS:
        raise ValidationError(f"像素数超限: {width * height}")
    dest_dir = WORKSPACE / "uploads"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{uuid.uuid4().hex[:12]}.png"
    rgba.save(dest, "PNG")
    return dest, width, height


# ------------------------------------------------------------------ 任务
def jobs_submit(
    image: str,
    *,
    mode: str = "demo",
    reference: str | None = None,
    resolution: int = 1280,
    steps: int = 30,
    seed: int = 42,
    low_vram_mode: str = "bf16",
    group_offload: bool = False,
    depth_resolution: int = 768,
    tblr_split: bool = True,
    tag_preset: str = "v3-23",
    timeout_s: int = 900,
    output_dir: str | None = None,
    wait: bool = False,
    progress_cb: ProgressCb | None = None,
) -> dict[str, Any]:
    """提交任务；wait=True 时同步等待并导出产物到固定 results/。"""
    source, width, height = _validate_source(Path(image).expanduser().resolve())
    ref_path = _validate_source(Path(reference).expanduser().resolve())[0] if reference else None
    registry, seethrough, marigold, manager = _components()
    try:
        if mode == "seethrough":
            state = registry.state("seethrough")
            if state != "READY":
                from app.errors import ModelNotReady

                raise ModelNotReady(
                    "See-Through 未就绪：官方仓库或权重缺失，拒绝静默假拆层",
                    details={"missing": registry.preflight("seethrough").get("missing", [])},
                )
        params = {
            "resolution": resolution,
            "steps": steps,
            "seed": seed,
            "low_vram_mode": low_vram_mode,
            "group_offload": group_offload,
            "depth_resolution": depth_resolution,
            "tblr_split": tblr_split,
            "tag_preset": tag_preset,
            "timeout_s": timeout_s,
        }
        job = manager.submit(
            mode=mode,
            image_path=source,
            reference_path=ref_path,
            canvas_size=(width, height),
            work_root=WORKSPACE / "jobs",
            params=params,
        )
        payload: dict[str, Any] = {"job": job.to_dict(), "mode": "direct"}
        if wait:
            terminal = _wait_job(manager, job, progress_cb)
            payload["job"] = terminal.to_dict()
            if terminal.status != "SUCCEEDED":
                _raise_job_error(terminal)
            payload["export"] = export_job(
                terminal.id,
                fmt="png",
                output_dir=output_dir,
                manager=manager,
            )
        return payload
    finally:
        _shutdown(manager)


def _raise_job_error(job: Job) -> None:
    """还原工作线程抛出的 AppError 语义（JobManager 收进 job.error 后丢失类型）。"""
    err = job.error or {}
    code = str(err.get("code") or "BUSINESS_ERROR")
    message = str(err.get("message") or job.message or "任务失败")
    if code in {"OPTIONAL_CAPABILITY_UNAVAILABLE", "MODEL_NOT_READY", "MODEL_LOAD_FAILED", "DEPTH_UNAVAILABLE"}:
        from app.errors import CapabilityUnavailable, DepthUnavailable, ModelLoadFailed, ModelNotReady

        mapping = {
            "OPTIONAL_CAPABILITY_UNAVAILABLE": CapabilityUnavailable,
            "MODEL_NOT_READY": ModelNotReady,
            "MODEL_LOAD_FAILED": ModelLoadFailed,
            "DEPTH_UNAVAILABLE": DepthUnavailable,
        }
        raise mapping[code](message, details=err.get("details"))
    raise AppError(f"任务失败: {job.status} {message}")


def _wait_job(manager: JobManager, job: Job, progress_cb: ProgressCb | None, timeout_s: float = 3600) -> Job:
    deadline = time.monotonic() + timeout_s
    last: tuple[str, str] | None = None
    while time.monotonic() < deadline:
        with job.lock:
            status, stage, progress = job.status, job.stage, job.progress
        if (status, stage) != last:
            last = (status, stage)
            if progress_cb:
                progress_cb(stage, progress / 100.0)
        if status in {"SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT"}:
            return job
        time.sleep(0.2)
    raise ValidationError(f"等待任务 {job.id} 超时（{timeout_s:.0f}s）")


def jobs_list() -> dict[str, Any]:
    """进程内直调无跨命令状态，返回说明引导使用 --server。"""
    return {
        "jobs": [],
        "note": "直调模式每命令独立进程，JobManager 不跨进程持久化；查询请走 --server 复用常驻服务。",
    }


def jobs_show(job_id: str) -> dict[str, Any]:
    raise NotFound(f"直调模式无法查询其它进程的任务 {job_id}；请使用 --server 复用常驻服务")


def jobs_cancel(job_id: str) -> dict[str, Any]:
    raise NotFound(f"直调模式无法取消其它进程的任务 {job_id}；请使用 --server 复用常驻服务")


def _get_job(manager: JobManager, job_id: str) -> Job:
    return manager.get(job_id)


def _require_success(manager: JobManager, job_id: str) -> Job:
    return manager.require_success(job_id)


def layers_list(job_id: str) -> dict[str, Any]:
    registry, _, _, manager = _components()
    try:
        job = _require_success(manager, job_id)
        return {
            "job_id": job.id,
            "layers": [layer.public(f"/api/jobs/{job.id}/layers/{layer.id}/png") for layer in sorted(job.layers, key=lambda x: x.order)],
            "layers_version": job.layers_version,
            "note": "直调模式任务不跨进程；请用 layers submit --wait 在同进程获得图层，或走 --server。",
        }
    finally:
        _shutdown(manager)


def export_job(
    job_id: str,
    *,
    fmt: str = "png",
    output_dir: str | None = None,
    manager: JobManager | None = None,
) -> dict[str, Any]:
    own = manager is None
    if own:
        _, _, _, manager = _components()
    assert manager is not None
    try:
        job = _require_success(manager, job_id)
        target_dir = Path(output_dir).expanduser().resolve() if output_dir else RESULTS_DIR / job_id
        target_dir.mkdir(parents=True, exist_ok=True)
        prefix = "DEMO_" if job.demo else ""
        if fmt == "png":
            image = composite_layers(job.layers, job.canvas_size)
            if job.demo:
                image = stamp_demo(image)
            path = target_dir / f"{prefix}layered_{job.id[:8]}.png"
            image.save(path, "PNG")
            return {"format": "png", "path": str(path), "bytes": path.stat().st_size, "demo": job.demo}
        path = target_dir / f"{prefix}layered_{job.id[:8]}.psd"
        export_psd(path, job.layers, job.canvas_size)
        verification = verify_psd(path, job.layers, job.canvas_size)
        if not verification.get("ok"):
            path.unlink(missing_ok=True)
            from app.errors import ExportVerificationFailed

            raise ExportVerificationFailed("PSD reopen 断言失败，已删除产物", details={"verification": verification})
        return {
            "format": "psd",
            "path": str(path),
            "bytes": path.stat().st_size,
            "verification": verification,
            "demo": job.demo,
        }
    finally:
        if own:
            _shutdown(manager)


def composite_export(job_id: str, output_dir: str | None = None, include_hidden: bool = False) -> dict[str, Any]:
    _, _, _, manager = _components()
    try:
        job = _require_success(manager, job_id)
        image = composite_layers(job.layers, job.canvas_size, include_hidden=include_hidden)
        if job.demo:
            image = stamp_demo(image)
        target_dir = Path(output_dir).expanduser().resolve() if output_dir else RESULTS_DIR / job_id
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / f"{'DEMO_' if job.demo else ''}composite_{job.id[:8]}.png"
        image.save(path, "PNG")
        return {"path": str(path), "bytes": path.stat().st_size, "size": list(image.size), "demo": job.demo}
    finally:
        _shutdown(manager)


def depth_export(job_id: str, output_dir: str | None = None) -> dict[str, Any]:
    _, _, _, manager = _components()
    try:
        job = _require_success(manager, job_id)
        image = render_depth_preview(job.layers, job.canvas_size)
        if image is None:
            from app.errors import DepthUnavailable

            raise DepthUnavailable("当前任务没有深度数据")
        target_dir = Path(output_dir).expanduser().resolve() if output_dir else RESULTS_DIR / job_id
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / f"{'DEMO_' if job.demo else ''}depth_{job.id[:8]}.png"
        image.save(path, "PNG")
        return {"path": str(path), "bytes": path.stat().st_size, "demo": job.demo}
    finally:
        _shutdown(manager)


def artifacts_list(job_id: str) -> dict[str, Any]:
    _, _, _, manager = _components()
    try:
        job = _require_success(manager, job_id)
        return {"artifacts": list(job.artifacts), "note": "直调模式任务不跨进程；请用 --server 查询常驻服务的产物。"}
    finally:
        _shutdown(manager)


def _submit_wait_action(
    image: str,
    *,
    mode: str,
    action: Callable[[Job, JobManager, Path], dict[str, Any]],
    reference: str | None = None,
    output_dir: str | None = None,
    progress_cb: ProgressCb | None = None,
    **params: Any,
) -> dict[str, Any]:
    """一进程内完成：提交 → 等待 → 执行 action（五类动作直调路径）。"""
    source, width, height = _validate_source(Path(image).expanduser().resolve())
    ref_path = _validate_source(Path(reference).expanduser().resolve())[0] if reference else None
    registry, _, _, manager = _components()
    try:
        if mode == "seethrough" and registry.state("seethrough") != "READY":
            from app.errors import ModelNotReady

            raise ModelNotReady(
                "See-Through 未就绪：官方仓库或权重缺失，拒绝静默假拆层",
                details={"missing": registry.preflight("seethrough").get("missing", [])},
            )
        job_params = {
            "resolution": int(params.get("resolution", 1280)),
            "steps": int(params.get("steps", 30)),
            "seed": int(params.get("seed", 42)),
            "low_vram_mode": str(params.get("low_vram_mode", "bf16")),
            "group_offload": bool(params.get("group_offload", False)),
            "depth_resolution": int(params.get("depth_resolution", 768)),
            "tblr_split": bool(params.get("tblr_split", True)),
            "tag_preset": str(params.get("tag_preset", "v3-23")),
            "timeout_s": int(params.get("timeout_s", 900)),
        }
        # S4：可选能力前置校验——在提交前 0 秒拦截，绝不启动必然失败的推理。
        if mode == "seethrough" and job_params["low_vram_mode"] in ("nf4", "blockswap"):
            from app.capabilities import capability_map

            key = job_params["low_vram_mode"]
            cap = capability_map(registry).get(key, {})
            if not cap.get("available", False):
                from app.errors import CapabilityUnavailable

                raise CapabilityUnavailable(
                    f"可选能力未就绪：{cap.get('label', key)}；{cap.get('reason', '')}",
                    details={"key": key, "missing": cap.get("missing", [])},
                )
        if mode == "seethrough" and job_params["tblr_split"]:
            from app.capabilities import capability_map

            cap = capability_map(registry).get("tblr_split", {})
            if not cap.get("available", False):
                from app.errors import CapabilityUnavailable

                raise CapabilityUnavailable(
                    f"可选能力未就绪：{cap.get('label', 'TBLR')}；{cap.get('reason', '')}",
                    details={"key": "tblr_split", "missing": cap.get("missing", [])},
                )

        job = manager.submit(
            mode=mode,
            image_path=source,
            reference_path=ref_path,
            canvas_size=(width, height),
            work_root=WORKSPACE / "jobs",
            params=job_params,
        )
        terminal = _wait_job(manager, job, progress_cb)
        if terminal.status != "SUCCEEDED":
            _raise_job_error(terminal)
        target_dir = Path(output_dir).expanduser().resolve() if output_dir else RESULTS_DIR / terminal.id
        target_dir.mkdir(parents=True, exist_ok=True)
        data = action(terminal, manager, target_dir)
        return {"job": terminal.to_dict(), "mode": "direct", "data": data}
    finally:
        _shutdown(manager)


def layers_run(image: str, **kwargs: Any) -> dict[str, Any]:
    """提交拆层任务并列出图层（含本地 PNG 路径）。"""
    def _action(job: Job, manager: JobManager, out: Path) -> dict[str, Any]:
        items = []
        for layer in sorted(job.layers, key=lambda x: x.order):
            target = out / f"{layer.order:02d}_{safe_filename(layer.name)}.png"
            Image.open(layer.path).convert("RGBA").save(target, "PNG")
            info = layer.public()
            info["path"] = str(target)
            items.append(info)
        return {"layers": items, "layers_version": job.layers_version, "canvas": list(job.canvas_size)}

    return _submit_wait_action(image, mode=kwargs.pop("mode", "demo"), action=_action, **kwargs)


def composite_run(image: str, *, include_hidden: bool = False, **kwargs: Any) -> dict[str, Any]:
    def _action(job: Job, manager: JobManager, out: Path) -> dict[str, Any]:
        img = composite_layers(job.layers, job.canvas_size, include_hidden=include_hidden)
        if job.demo:
            img = stamp_demo(img)
        path = out / f"{'DEMO_' if job.demo else ''}composite_{job.id[:8]}.png"
        img.save(path, "PNG")
        return {"path": str(path), "bytes": path.stat().st_size, "size": list(img.size), "demo": job.demo}

    return _submit_wait_action(image, mode=kwargs.pop("mode", "demo"), action=_action, **kwargs)


def depth_run(image: str, **kwargs: Any) -> dict[str, Any]:
    def _action(job: Job, manager: JobManager, out: Path) -> dict[str, Any]:
        img = render_depth_preview(job.layers, job.canvas_size)
        if img is None:
            from app.errors import DepthUnavailable

            raise DepthUnavailable("当前任务没有深度数据")
        path = out / f"{'DEMO_' if job.demo else ''}depth_{job.id[:8]}.png"
        img.save(path, "PNG")
        return {"path": str(path), "bytes": path.stat().st_size, "demo": job.demo}

    return _submit_wait_action(image, mode=kwargs.pop("mode", "demo"), action=_action, **kwargs)


def export_run(image: str, *, fmt: str = "png", **kwargs: Any) -> dict[str, Any]:
    def _action(job: Job, manager: JobManager, out: Path) -> dict[str, Any]:
        if fmt == "png":
            img = composite_layers(job.layers, job.canvas_size)
            if job.demo:
                img = stamp_demo(img)
            path = out / f"{'DEMO_' if job.demo else ''}layered_{job.id[:8]}.png"
            img.save(path, "PNG")
            return {"format": "png", "path": str(path), "bytes": path.stat().st_size, "demo": job.demo}
        path = out / f"{'DEMO_' if job.demo else ''}layered_{job.id[:8]}.psd"
        export_psd(path, job.layers, job.canvas_size)
        verification = verify_psd(path, job.layers, job.canvas_size)
        if not verification.get("ok"):
            path.unlink(missing_ok=True)
            from app.errors import ExportVerificationFailed

            raise ExportVerificationFailed("PSD reopen 断言失败，已删除产物", details={"verification": verification})
        return {"format": "psd", "path": str(path), "bytes": path.stat().st_size, "verification": verification, "demo": job.demo}

    return _submit_wait_action(image, mode=kwargs.pop("mode", "demo"), action=_action, **kwargs)


def artifacts_run(image: str, **kwargs: Any) -> dict[str, Any]:
    """提交任务并列出导出产物（demo/seethrough 均落 results/）。"""
    def _action(job: Job, manager: JobManager, out: Path) -> dict[str, Any]:
        items = []
        for spec in (("png", composite_layers(job.layers, job.canvas_size)),):
            img = spec[1]
            if job.demo:
                img = stamp_demo(img)
            path = out / f"{'DEMO_' if job.demo else ''}layered_{job.id[:8]}.png"
            img.save(path, "PNG")
            items.append({"format": "png", "path": str(path), "bytes": path.stat().st_size})
        return {"artifacts": items, "demo": job.demo}

    return _submit_wait_action(image, mode=kwargs.pop("mode", "demo"), action=_action, **kwargs)


def batch_run(
    inputs: list[str],
    *,
    mode: str = "demo",
    output_dir: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """串行批量处理；逐张 submit + wait + 导出，汇总成功/失败。"""
    results: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    for source in inputs:
        item_dir = str(Path(output_dir).expanduser().resolve() / Path(source).stem) if output_dir else None
        try:
            data = jobs_submit(source, mode=mode, output_dir=item_dir, wait=True, **kwargs)
            results.append({"input": source, "job": data["job"]["job_id"], "export": data.get("export")})
        except AppError as exc:
            failures.append({"input": source, "error": exc.message, "code": exc.code})
        except Exception as exc:  # noqa: BLE001
            failures.append({"input": source, "error": str(exc), "code": "BUSINESS_ERROR"})
    return {"succeeded": len(results), "failed": len(failures), "results": results, "failures": failures}


__all__ = [
    "IMAGE_EXTENSIONS",
    "RESULTS_DIR",
    "artifacts_list",
    "artifacts_run",
    "batch_run",
    "composite_export",
    "composite_run",
    "depth_export",
    "depth_run",
    "download_list",
    "engines",
    "export_job",
    "export_run",
    "jobs_cancel",
    "jobs_list",
    "jobs_show",
    "jobs_submit",
    "layers_list",
    "layers_run",
    "model_load",
    "model_unload",
    "models_list",
    "models_show",
    "presets",
    "system_config",
    "system_health",
    "system_status",
]
