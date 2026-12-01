#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 ReSerendipity
# SPDX-License-Identifier: Apache-2.0
"""CLI 远程层：复用已运行的常驻 Web 服务（省服务启动 + 共享任务状态）。

端点契约（2026-11-26 实测 httpx，见 S3 调研记录）：
- 全部 JSON 端点直接返回裸 dict（非 Result 信封）——与 skill 模板的 TTS 不同；
- ``POST /api/uploads`` multipart（file + role form）→ 201 + ``{upload_id,...}``；
- ``POST /api/jobs`` JSON（``{upload_id, mode, params}``）→ 202 + job dict；
- ``GET /api/jobs/{id}`` → job dict，``status`` 终态 SUCCEEDED/FAILED/...；
- ``GET /api/jobs/{id}/layers`` → layers dict；``composite.png`` / ``depth.png`` → 裸 PNG binary；
- ``POST /api/jobs/{id}/export`` JSON（``{format}``）→ ``{artifact:{artifact_id,url,...}}``；
- ``GET /api/artifacts/{id}`` → binary（PSD 可达 MB 级，流式下载）；
- 无 CSRF / 无鉴权中间件（源码搜索 + 实测响应头确认）。

设计纪律：
- 服务发现：显式 ``--server`` > 环境变量 ``LAYERED_CLI_SERVER`` > 端口文件 ``.server_port``；
- 2 秒短超时探测，6 种降级路径一律回落直调，行为不退化；
- 只让五类动作 + batch 走 HTTP，其余（models/system/model/engines/download）直调。
"""

from __future__ import annotations

import os
import re
import stat
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from app.config import ROOT
from app.pipeline.layers import safe_filename

ProgressCb = Callable[[str, float], None]

SERVER_ENV = "LAYERED_CLI_SERVER"
PORT_FILES = (
    ROOT / ".server_port",  # CLI 直跑 / 开发态（项目根）
)
PROBE_TIMEOUT = 2.0
REQUEST_TIMEOUT = 30.0


class RemoteError(RuntimeError):
    """远程服务不可用或返回错误。"""


def _normalize(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        url = f"http://{url}"
    return url


def discover_server(explicit: str | None = None) -> str | None:
    """服务发现优先级：显式 URL > 环境变量 > 端口文件。返回 None 表示无服务。"""
    if explicit:
        return _normalize(explicit)
    env = os.environ.get(SERVER_ENV, "").strip()
    if env:
        return _normalize(env)
    for path in PORT_FILES:
        try:
            raw = path.read_text(encoding="ascii").strip()
            if raw.isdigit() and 0 < int(raw) < 65536:
                return f"http://127.0.0.1:{raw}"
        except (OSError, UnicodeDecodeError):
            continue
    return None


def probe(base_url: str, timeout: float = PROBE_TIMEOUT) -> dict[str, Any]:
    """探测远端是否为本项目健康服务（2 秒短超时）。"""
    url = _normalize(base_url)
    try:
        with httpx.Client(base_url=url, timeout=timeout, trust_env=True) as client:
            resp = client.get("/api/health")
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise RemoteError(f"无法连接常驻服务 {url}: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("status") != "ok":
        raise RemoteError(f"服务非健康状态: {payload}")
    if payload.get("app") != "Layered-Compact":
        raise RemoteError(f"端口上不是 Layered-Compact 服务: {payload.get('app')}")
    return payload


def available(base_url: str | None) -> bool:
    """供 CLI 决定是否走 HTTP；任何异常返回 False（降级路径 1）。"""
    if not base_url:
        return False
    try:
        probe(base_url)
        return True
    except RemoteError:
        return False


def _client(base_url: str, timeout: float = REQUEST_TIMEOUT) -> httpx.Client:
    return httpx.Client(base_url=_normalize(base_url), timeout=timeout, trust_env=True)


def _check(resp: httpx.Response, label: str) -> dict[str, Any]:
    """HTTP 错误 → 统一错误码（映射表见 cli_output.HTTP_STATUS_ERROR）。"""
    if resp.status_code >= 400:
        try:
            payload = resp.json()
            err = payload.get("error", {}) if isinstance(payload, dict) else {}
            code = err.get("code") or "BUSINESS_ERROR"
            message = err.get("message") or f"{label} HTTP {resp.status_code}"
        except Exception:  # noqa: BLE001
            code, message = "BUSINESS_ERROR", f"{label} HTTP {resp.status_code}: {resp.text[:120]}"
        raise RemoteError(f"{message} [{code}]")
    return resp.json() if "json" in resp.headers.get("content-type", "") else {}


def upload(base_url: str, image: str, role: str = "source") -> dict[str, Any]:
    with open(image, "rb") as fh:
        with _client(base_url) as client:
            resp = client.post(
                "/api/uploads",
                files={"file": (Path(image).name, fh, "image/png")},
                data={"role": role},
            )
    data = _check(resp, "上传")
    upload_id = data.get("upload_id")
    if not upload_id:
        raise RemoteError("上传未返回 upload_id")
    return data


def submit_job(base_url: str, upload_id: str, *, mode: str = "demo", params: dict[str, Any] | None = None, reference_id: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"upload_id": upload_id, "mode": mode, "params": params or {}}
    if reference_id:
        body["reference_upload_id"] = reference_id
    with _client(base_url) as client:
        resp = client.post("/api/jobs", json=body)
    data = _check(resp, "提交任务")
    if not data.get("job_id"):
        raise RemoteError("提交未返回 job_id")
    return data


def wait_job(
    base_url: str,
    job_id: str,
    *,
    timeout_s: float = 3600,
    interval: float = 0.5,
    progress_cb: ProgressCb | None = None,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last: tuple[str, int] | None = None
    with _client(base_url) as client:
        while time.monotonic() < deadline:
            resp = client.get(f"/api/jobs/{job_id}")
            data = _check(resp, "查询任务")
            status = data.get("status", "")
            key = (status, int(data.get("progress") or 0))
            if key != last:
                last = key
                if progress_cb:
                    progress_cb(data.get("stage", status), key[1] / 100.0)
            if status in {"SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT"}:
                if status == "FAILED":
                    err = data.get("error") or {}
                    raise RemoteError(f"任务失败: {err.get('message', status)} [{err.get('code', '')}]")
                return data
            time.sleep(interval)
    raise RemoteError(f"任务 {job_id} 等待超时（{timeout_s:.0f}s）")


def layers(base_url: str, job_id: str) -> dict[str, Any]:
    with _client(base_url) as client:
        return _check(client.get(f"/api/jobs/{job_id}/layers"), "查询图层")


def _reject_reparse(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    attributes = getattr(info, "st_file_attributes", 0)
    if stat.S_ISLNK(info.st_mode) or attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        raise RemoteError(f"拒绝写入 reparse point: {path}")


def safe_download_target(output_dir: str | Path, filename: str, allowed_extensions: set[str]) -> Path:
    """Build a contained, non-reparse download path from an untrusted name."""
    raw = Path(filename)
    if raw.is_absolute() or not raw.name or any(part in ("", ".", "..") for part in raw.parts) or len(raw.parts) != 1:
        raise RemoteError(f"非法下载文件名: {filename!r}")
    if raw.suffix.lower() not in allowed_extensions:
        raise RemoteError(f"不允许的下载扩展名: {raw.suffix}")
    root = Path(output_dir).expanduser().resolve()
    target = root / raw.name
    try:
        target.parent.resolve().relative_to(root)
    except ValueError as exc:
        raise RemoteError(f"下载目标越界: {target}") from exc
    current = root
    for part in target.relative_to(root).parts:
        current = current / part
        _reject_reparse(current)
    return target


def artifact_target(output_dir: str | Path, artifact_id: str, format_name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", artifact_id or ""):
        raise RemoteError("非法 artifact_id")
    extensions = {"png": ".png", "psd": ".psd"}
    if format_name not in extensions:
        raise RemoteError(f"不支持的 artifact 格式: {format_name}")
    return safe_download_target(output_dir, f"{artifact_id}{extensions[format_name]}", {extensions[format_name]})


def _download_stream(base_url: str, url: str, target: Path) -> dict[str, Any]:
    """Stream to a unique no-follow temporary file, then atomically publish it."""
    target = Path(target)
    _reject_reparse(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    _reject_reparse(target.parent)
    fd, raw_tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    tmp = Path(raw_tmp)
    try:
        with os.fdopen(fd, "wb") as fh:
            with _client(base_url, timeout=120.0) as client:
                with client.stream("GET", url) as resp:
                    if resp.status_code >= 400:
                        raise RemoteError(f"下载失败 HTTP {resp.status_code}: {url}")
                    for chunk in resp.iter_bytes(chunk_size=64 * 1024):
                        fh.write(chunk)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return {"path": str(target), "bytes": target.stat().st_size}


def export_asset(
    base_url: str,
    job_id: str,
    fmt: str,
    target: Path | None = None,
    *,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """PNG/PSD 导出：POST /export 拿 artifact，再流式 GET /artifacts/{id}。"""
    if fmt not in {"png", "psd"}:
        raise RemoteError(f"不支持的导出格式: {fmt}")
    with _client(base_url) as client:
        data = _check(client.post(f"/api/jobs/{job_id}/export", json={"format": fmt}), "导出")
    artifact = data.get("artifact") or {}
    artifact_id = artifact.get("artifact_id")
    if not artifact_id:
        raise RemoteError("导出未返回 artifact_id")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", str(artifact_id)):
        raise RemoteError("非法 artifact_id")
    if output_dir is not None:
        target = artifact_target(output_dir, str(artifact_id), fmt)
    elif target is not None:
        target = safe_download_target(target.parent, target.name, {f".{fmt}"})
    else:
        raise RemoteError("导出缺少输出目录")
    result = _download_stream(base_url, f"/api/artifacts/{artifact_id}", target)
    result.update({"format": fmt, "demo": bool(artifact.get("filename", "").startswith("DEMO_"))})
    return result


def composite_png(base_url: str, job_id: str, target: Path, include_hidden: bool = False) -> dict[str, Any]:
    url = f"/api/jobs/{job_id}/composite.png"
    if include_hidden:
        url += "?include_hidden=true"
    return _download_stream(base_url, url, target)


def depth_png(base_url: str, job_id: str, target: Path) -> dict[str, Any]:
    return _download_stream(base_url, f"/api/jobs/{job_id}/depth.png", target)


def layer_png(base_url: str, job_id: str, layer_id: str, target: Path) -> dict[str, Any]:
    return _download_stream(base_url, f"/api/jobs/{job_id}/layers/{layer_id}/png", target)


def run_action(
    base_url: str,
    action: str,
    image: str,
    *,
    mode: str = "demo",
    params: dict[str, Any] | None = None,
    output_dir: Path,
    fmt: str = "png",
    progress_cb: ProgressCb | None = None,
) -> dict[str, Any]:
    """五类动作的 HTTP 统一入口：upload → submit → wait → 动作落地。"""
    if not available(base_url):
        raise RemoteError("服务不可用（降级路径 1）")
    upload_data = upload(base_url, image, "source")
    if not upload_data.get("width") or not upload_data.get("height"):
        raise RemoteError("上传响应缺 width/height（降级路径 2）")
    submitted = submit_job(base_url, upload_data["upload_id"], mode=mode, params=params)
    job_id = submitted["job_id"]
    job = wait_job(base_url, job_id, progress_cb=progress_cb)
    if job.get("status") != "SUCCEEDED":
        raise RemoteError(f"任务未成功: {job.get('status')}（降级路径 3）")
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = safe_filename(Path(image).stem, "image")
    job_part = safe_filename(str(job_id), "job")[:12]
    if action == "layers":
        layer_data = layers(base_url, job_id)
        items = []
        for layer in layer_data.get("layers", []):
            order = int(layer["order"])
            name = safe_filename(str(layer.get("name", "layer")))
            target = safe_download_target(output_dir, f"{order:02d}_{name}.png", {".png"})
            layer_png(base_url, job_id, layer["id"], target)
            items.append({**layer, "path": str(target)})
        return {"job": job, "mode": "remote", "data": {"layers": items, "layers_version": layer_data.get("layers_version")}}
    if action == "composite":
        target = safe_download_target(output_dir, f"{stem}_composite_{job_part}.png", {".png"})
        result = composite_png(base_url, job_id, target)
        return {"job": job, "mode": "remote", "data": result}
    if action == "depth":
        target = safe_download_target(output_dir, f"{stem}_depth_{job_part}.png", {".png"})
        result = depth_png(base_url, job_id, target)
        return {"job": job, "mode": "remote", "data": result}
    if action == "export":
        result = export_asset(base_url, job_id, fmt, output_dir=output_dir)
        return {"job": job, "mode": "remote", "data": result}
    if action == "artifacts":
        result = export_asset(base_url, job_id, "png", output_dir=output_dir)
        return {"job": job, "mode": "remote", "data": {"artifacts": [result]}}
    raise RemoteError(f"未知远程动作: {action}")


__all__ = [
    "PORT_FILES",
    "SERVER_ENV",
    "RemoteError",
    "artifact_target",
    "available",
    "composite_png",
    "depth_png",
    "discover_server",
    "export_asset",
    "layer_png",
    "layers",
    "probe",
    "run_action",
    "safe_download_target",
    "submit_job",
    "upload",
    "wait_job",
]
