#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 ReSerendipity
# SPDX-License-Identifier: Apache-2.0
"""Layered-Compact 统一命令行入口。

用法:
    layered --help
    layered models list --json
    layered system status --json
    layered layers run -i photo.png --json          # 单条拆层（DEMO）
    layered layers run -i photo.png --mode seethrough -o results/ --json
    layered export run -i photo.png --format psd --json
    layered batch run -i dir/ --json
    layered serve --host 127.0.0.1 --port 8765
    layered --json models list                        # --json 任意位置生效

设计（详见 docs/ADR-CLI.md）：
- Result 信封 + Human/JSON 双输出 + 语义退出码，供人 / AI agent 自动化调用；
- 默认直调 service layer；--server 指定常驻服务时五类动作走 HTTP（S3）；
- ``--json`` 做 argv 预提取，任意位置生效；stdout 只承载结果，日志走 stderr；
- 脚本直跑无包上下文时 sys.path 兜底 + 绝对导入；``sys.exit(main())`` 保证退出码。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

# 脚本直跑无包上下文时兜底：把项目根注入 sys.path。
# 安装态：本文件在 <root>/app/integrated_app/cli.py，上溯三级即 <root> 的父？
# <root>/app/integrated_app/cli.py → dirname×1=integrated_app, ×2=app, ×3=<root>。
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from app.errors import AppError  # noqa: E402
from app.integrated_app.cli_output import (  # noqa: E402
    EXIT_USAGE_ERROR,
    Result,
    begin_json_mode,
    emit,
    end_json_mode,
)
from app.integrated_app.family_cli import handle_meta_command  # noqa: E402

APP_VERSION = "0.1.0"
_LOG = logging.getLogger("layered.cli")


def _add_job_params(parser: argparse.ArgumentParser) -> None:
    """五类动作共享的任务参数（提交路径）。"""
    parser.add_argument("-i", "--input", required=True, help="输入图片文件（PNG/JPEG）")
    parser.add_argument("-r", "--reference", default=None, help="可选参考图")
    parser.add_argument("--mode", choices=["demo", "seethrough"], default="demo", help="引擎模式（默认 demo）")
    parser.add_argument("-o", "--output-dir", default=None, help="产物目录（默认 results/<job_id>/）")
    parser.add_argument("--resolution", type=int, default=1280, choices=[512, 768, 1024, 1280])
    parser.add_argument("--steps", type=int, default=30)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--low-vram-mode", choices=["bf16", "group_offload", "nf4", "blockswap"], default="bf16")
    parser.add_argument("--group-offload", action="store_true")
    parser.add_argument("--depth-resolution", type=int, default=768, choices=[640, 720, 768])
    parser.add_argument("--no-tblr", action="store_true", help="关闭 TBLR 左右细分（跳过 LaMa 依赖）")
    parser.add_argument("--tag-preset", choices=["v3-23", "v2-19"], default="v3-23")
    parser.add_argument("--timeout", type=int, default=900, help="任务超时秒数")
    parser.add_argument("--server", default=None, help="复用常驻服务地址（如 http://127.0.0.1:8765）")
    parser.add_argument("--no-remote", action="store_true", help="强制直调，忽略服务发现")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="layered",
        description="Layered-Compact CLI（本地动漫插画图层拆分与 PSD 导出）",
    )
    parser.add_argument("--version", action="version", version=f"layered {APP_VERSION}")
    parser.add_argument("--server", default=None, help="复用常驻服务地址（全局）")
    parser.add_argument("--no-remote", action="store_true", help="强制直调，忽略服务发现（全局）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_help = sub.add_parser("help", help="输出完整命令树；--json 输出机器可读契约")
    p_help.add_argument("command_path", nargs="*", help="要查看的子命令路径，如 layers update")
    sub.add_parser("doctor", help="环境自检：Python/版本源/数据目录/磁盘/端口/发布工具链")

    # ---- 五类动作 ----
    p_layers = sub.add_parser("layers", help="图层拆分与编辑")
    layers_sub = p_layers.add_subparsers(dest="action", required=True)
    pl_run = layers_sub.add_parser("run", help="提交拆层任务并列出图层")
    _add_job_params(pl_run)
    layers_sub.add_parser("list", help="列出任务图层（需 --server）").add_argument("job_id")
    layers_sub.add_parser("show", help="查看单个图层（需 --server）").add_argument("layer_id")
    pl_update = layers_sub.add_parser("update", help="重命名/显隐图层（需 --server）")
    pl_update.add_argument("job_id")
    pl_update.add_argument("layer_id")
    pl_update.add_argument("--name", default=None, help="新图层名")
    pl_update.add_argument("--visible", action="store_true", help="设为可见")
    pl_update.add_argument("--hidden", action="store_true", help="设为隐藏")
    pl_order = layers_sub.add_parser("order", help="按给定 id 顺序重排图层（需 --server）")
    pl_order.add_argument("job_id")
    pl_order.add_argument("ids", nargs="+", help="图层 id，按目标顺序")
    pl_sort = layers_sub.add_parser("sort-by-depth", help="按深度重排图层（需 --server）")
    pl_sort.add_argument("job_id")
    pl_png = layers_sub.add_parser("png", help="下载单层 PNG（需 --server）")
    pl_png.add_argument("job_id")
    pl_png.add_argument("layer_id")
    pl_png.add_argument("-o", "--output-dir", default="output")

    p_composite = sub.add_parser("composite", help="合成 PNG")
    comp_sub = p_composite.add_subparsers(dest="action", required=True)
    pc_run = comp_sub.add_parser("export", help="提交任务并导出合成 PNG")
    _add_job_params(pc_run)
    pc_run.add_argument("--include-hidden", action="store_true", help="包含隐藏图层")

    p_depth = sub.add_parser("depth", help="深度预览")
    depth_sub = p_depth.add_subparsers(dest="action", required=True)
    pd_run = depth_sub.add_parser("export", help="提交任务并导出深度预览")
    _add_job_params(pd_run)

    p_export = sub.add_parser("export", help="导出 PNG / PSD")
    export_sub = p_export.add_subparsers(dest="action", required=True)
    pe_run = export_sub.add_parser("run", help="提交任务并导出产物")
    _add_job_params(pe_run)
    pe_run.add_argument("--format", choices=["png", "psd"], default="png")

    p_artifacts = sub.add_parser("artifacts", help="产物查询")
    art_sub = p_artifacts.add_subparsers(dest="action", required=True)
    pa_run = art_sub.add_parser("run", help="提交任务并列出产物")
    _add_job_params(pa_run)
    art_sub.add_parser("list", help="列出任务产物（需 --server）").add_argument("job_id")
    art_sub.add_parser("get", help="下载产物（需 --server）").add_argument("artifact_id")

    # ---- 任务 ----
    p_jobs = sub.add_parser("jobs", help="任务管理")
    jobs_sub = p_jobs.add_subparsers(dest="action", required=True)
    pj_submit = jobs_sub.add_parser("submit", help="提交任务")
    _add_job_params(pj_submit)
    jobs_sub.add_parser("list", help="列出任务（需 --server）")
    jobs_sub.add_parser("show", help="查看任务（需 --server）").add_argument("job_id")
    jobs_sub.add_parser("cancel", help="取消任务（需 --server）").add_argument("job_id")

    # ---- 数据类 ----
    p_models = sub.add_parser("models", help="模型盘点")
    models_sub = p_models.add_subparsers(dest="action", required=True)
    models_sub.add_parser("list", help="列出模型与权重状态")
    models_sub.add_parser("show", help="查看模型详情").add_argument("model_id")
    models_sub.add_parser("presets", help="列出显存预设")

    p_model = sub.add_parser("model", help="模型加载/卸载")
    model_sub = p_model.add_subparsers(dest="action", required=True)
    model_sub.add_parser("load", help="预检并加载模型").add_argument("model_id")
    model_sub.add_parser("unload", help="释放进程内缓存")

    sub.add_parser("engines", help="列出引擎与状态")
    p_download = sub.add_parser("download", help="权重下载地址与本地状态")
    p_download.add_subparsers(dest="action", required=True).add_parser("list", help="列出权重（不代下载）")

    # ---- batch ----
    p_batch = sub.add_parser("batch", help="批量处理")
    batch_sub = p_batch.add_subparsers(dest="action", required=True)
    pb_run = batch_sub.add_parser("run", help="串行批量处理")
    pb_run.add_argument("-i", "--input", required=True, help="输入目录")
    pb_run.add_argument("-o", "--output-dir", default=None)
    pb_run.add_argument("--mode", choices=["demo", "seethrough"], default="demo")
    pb_run.add_argument("--pattern", default="*", help="文件 glob 模式")
    pb_run.add_argument("--resume", action="store_true", help="按持久清单与产物哈希恢复批量任务")
    pb_run.add_argument("--max-attempts", type=int, default=3, help="每项最大尝试次数（默认 3）")
    pb_run.add_argument("--state-file", default=None, help="批量清单 JSON 路径")
    pb_run.add_argument("--server", default=None)
    pb_run.add_argument("--no-remote", action="store_true")

    # ---- 运维 ----
    p_serve = sub.add_parser("serve", help="独立拉起 FastAPI 服务")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)

    p_system = sub.add_parser("system", help="环境状态")
    system_sub = p_system.add_subparsers(dest="action", required=True)
    system_sub.add_parser("status", help="GPU / 权重 / 配置摘要")
    system_sub.add_parser("health", help="健康端点摘要")
    system_sub.add_parser("gpu", help="GPU 状态")
    system_sub.add_parser("config", help="配置摘要（递归脱敏）")

    return parser


def _job_kwargs(args: argparse.Namespace) -> dict:
    return {
        "reference": args.reference,
        "mode": args.mode,
        "output_dir": args.output_dir,
        "resolution": args.resolution,
        "steps": args.steps,
        "seed": args.seed,
        "low_vram_mode": args.low_vram_mode,
        "group_offload": args.group_offload,
        "depth_resolution": args.depth_resolution,
        "tblr_split": not args.no_tblr,
        "tag_preset": args.tag_preset,
        "timeout_s": args.timeout,
    }


def _configure_logging(verbose: bool) -> None:
    """CLI logging：日志一律 stderr，不污染 stdout 的 JSON 结果。"""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
    _LOG.handlers.clear()
    _LOG.addHandler(handler)
    _LOG.setLevel(logging.DEBUG if verbose else logging.WARNING)


def _resolve_remote(args: argparse.Namespace) -> str | None:
    """S3 服务发现：子命令显式 --server > 全局 --server > 环境 > 端口文件。"""
    if getattr(args, "no_remote", False):
        return None
    from app.integrated_app.cli_remote import available, discover_server

    explicit = getattr(args, "server", None)
    url = discover_server(explicit)
    return url if available(url) else None


def _dispatch(cmd: str, action: str | None, args: argparse.Namespace, as_json: bool) -> int:
    from app.integrated_app import cli_service as svc

    # 五类动作（提交路径）
    if cmd in ("layers", "composite", "depth", "export", "artifacts", "jobs"):
        if action in ("run", "export", "submit") or (cmd == "artifacts" and action == "run"):
            kwargs = _job_kwargs(args)
            progress = None if as_json else lambda stage, ratio: print(f"[{stage}] {ratio * 100:.0f}%", file=sys.stderr)
            remote = _resolve_remote(args)
            if remote and cmd != "jobs":
                # 6 种降级路径：远程层任一异常回落到直调，行为不退化。
                try:
                    from app.integrated_app import cli_remote as remote_svc

                    out = Path(kwargs["output_dir"]).expanduser().resolve() if kwargs["output_dir"] else svc.RESULTS_DIR
                    remote_action = {"layers": "layers", "composite": "composite", "depth": "depth", "export": "export", "artifacts": "artifacts"}[cmd]
                    params = {
                        "resolution": kwargs["resolution"],
                        "steps": kwargs["steps"],
                        "seed": kwargs["seed"],
                        "low_vram_mode": kwargs["low_vram_mode"],
                        "group_offload": kwargs["group_offload"],
                        "depth_resolution": kwargs["depth_resolution"],
                        "tblr_split": kwargs["tblr_split"],
                        "tag_preset": kwargs["tag_preset"],
                        "timeout_s": kwargs["timeout_s"],
                    }
                    data = remote_svc.run_action(
                        remote, remote_action, args.input, mode=kwargs["mode"], params=params,
                        output_dir=out, fmt=getattr(args, "format", "png"), progress_cb=progress,
                    )
                    result = Result.success(data, command=f"{cmd} {action}")
                    result.warnings = ["HTTP 复用常驻服务（省服务启动；模型仍按任务子进程加载）"]
                    return emit(result, as_json)
                except Exception as exc:  # noqa: BLE001 - 降级路径 4/5/6 统一回落
                    _LOG.warning("远程路径失败，回落直调: %s", exc)
            try:
                if cmd == "layers" and action == "run":
                    data = svc.layers_run(args.input, progress_cb=progress, **kwargs)
                elif cmd == "composite":
                    data = svc.composite_run(args.input, include_hidden=getattr(args, "include_hidden", False), progress_cb=progress, **kwargs)
                elif cmd == "depth":
                    data = svc.depth_run(args.input, progress_cb=progress, **kwargs)
                elif cmd == "export":
                    data = svc.export_run(args.input, fmt=getattr(args, "format", "png"), progress_cb=progress, **kwargs)
                elif cmd == "artifacts":
                    data = svc.artifacts_run(args.input, progress_cb=progress, **kwargs)
                else:
                    submitted = svc.jobs_submit(args.input, wait=True, progress_cb=progress, **kwargs)
                    data = {
                        "job": submitted["job"],
                        "mode": submitted["mode"],
                        "data": {"export": submitted.get("export")},
                    }
            except ModuleNotFoundError as exc:
                return emit(Result.failure(f"依赖缺失: {exc}", "NOT_READY", command=f"{cmd} {action}"), as_json)
            return emit(Result.success(data, command=f"{cmd} {action}"), as_json)

        # 查询/取消：有常驻服务时走 HTTP；否则直调（jobs list 有降级说明，其余明确 NOT_READY）。
        remote = _resolve_remote(args)
        if remote:
            from app.integrated_app import cli_remote as rmt

            if cmd == "jobs" and action == "list":
                with rmt._client(remote) as client:
                    data = rmt._check(client.get("/api/jobs"), "查询任务列表")
                return emit(Result.success(data, command="jobs list"), as_json)
            if cmd == "jobs" and action == "show":
                with rmt._client(remote) as client:
                    data = rmt._check(client.get(f"/api/jobs/{args.job_id}"), "查询任务")
                return emit(Result.success(data, command="jobs show"), as_json)
            if cmd == "jobs" and action == "cancel":
                with rmt._client(remote) as client:
                    data = rmt._check(client.post(f"/api/jobs/{args.job_id}/cancel"), "取消任务")
                return emit(Result.success(data, command="jobs cancel"), as_json)
            if cmd == "layers" and action == "list":
                return emit(Result.success(rmt.layers(remote, args.job_id), command="layers list"), as_json)
            if cmd == "layers" and action == "show":
                layer_data = rmt.layers(remote, args.job_id)
                found = next((item for item in layer_data.get("layers", []) if item["id"] == args.layer_id), None)
                if found is None:
                    return emit(Result.failure(f"图层不存在: {args.layer_id}", "NOT_FOUND", command="layers show"), as_json)
                return emit(Result.success(found, command="layers show"), as_json)
            if cmd == "layers" and action in ("update", "order", "sort-by-depth", "png"):
                if action == "update":
                    if args.visible and args.hidden:
                        return emit(Result.failure("--visible 与 --hidden 不能同时使用", "USAGE_ERROR", command="layers update"), as_json)
                    payload = {}
                    if args.name is not None:
                        payload["name"] = args.name
                    if args.visible or args.hidden:
                        payload["visible"] = bool(args.visible)
                    if not payload:
                        return emit(Result.failure("至少提供 --name / --visible / --hidden", "USAGE_ERROR", command="layers update"), as_json)
                    with rmt._client(remote) as client:
                        data = rmt._check(
                            client.patch(
                                f"/api/jobs/{args.job_id}/layers/{args.layer_id}",
                                json=payload,
                            ),
                            "更新图层",
                        )
                    return emit(Result.success(data, command="layers update"), as_json)
                if action == "order":
                    with rmt._client(remote) as client:
                        data = rmt._check(
                            client.put(
                                f"/api/jobs/{args.job_id}/layers/order",
                                json={"ids": list(args.ids)},
                            ),
                            "重排图层",
                        )
                    return emit(Result.success(data, command="layers order"), as_json)
                if action == "sort-by-depth":
                    with rmt._client(remote) as client:
                        data = rmt._check(
                            client.post(f"/api/jobs/{args.job_id}/sort-by-depth"),
                            "按深度重排图层",
                        )
                    return emit(Result.success(data, command="layers sort-by-depth"), as_json)
                with rmt._client(remote) as client:
                    response = client.get(
                        f"/api/jobs/{args.job_id}/layers/{args.layer_id}/png"
                    )
                    if response.status_code >= 400:
                        return emit(
                            Result.failure(f"下载单层 PNG 失败: HTTP {response.status_code}", "HTTP_ERROR"),
                            as_json,
                        )
                output_dir = Path(args.output_dir).expanduser()
                output_dir.mkdir(parents=True, exist_ok=True)
                target = output_dir / f"{args.layer_id}.png"
                target.write_bytes(response.content)
                return emit(
                    Result.success({"path": str(target), "bytes": len(response.content)}, command="layers png"),
                    as_json,
                )
            if cmd == "artifacts" and action == "list":
                with rmt._client(remote) as client:
                    job = rmt._check(client.get(f"/api/jobs/{args.job_id}"), "查询任务")
                return emit(Result.success({"artifacts": job.get("artifacts", [])}, command="artifacts list"), as_json)
            if cmd == "artifacts" and action == "get":
                with rmt._client(remote) as client:
                    job_list = rmt._check(client.get("/api/jobs"), "查询任务列表")
                for job in job_list.get("jobs", []):
                    for artifact in job.get("artifacts", []):
                        if artifact.get("artifact_id") == args.artifact_id:
                            target = rmt.artifact_target(svc.RESULTS_DIR, args.artifact_id, str(artifact.get("format", "")))
                            download_result = rmt._download_stream(remote, artifact["url"], target)
                            return emit(Result.success(download_result, command="artifacts get"), as_json)
                return emit(Result.failure(f"产物不存在: {args.artifact_id}", "NOT_FOUND", command="artifacts get"), as_json)

        if cmd == "jobs" and action == "list":
            return emit(Result.success(svc.jobs_list(), command="jobs list"), as_json)
        if cmd == "layers" and action in ("list", "show", "update", "order", "sort-by-depth", "png"):
            return emit(Result.failure("图层查询/编辑需 --server 复用常驻服务（S3）", "NOT_READY", command=f"layers {action}"), as_json)
        if cmd == "artifacts" and action in ("list", "get"):
            return emit(Result.failure("产物查询需 --server 复用常驻服务（S3）", "NOT_READY", command=f"artifacts {action}"), as_json)
        if cmd == "jobs" and action in ("show", "cancel"):
            return emit(Result.failure("任务查询/取消需 --server 复用常驻服务（S3）", "NOT_READY", command=f"jobs {action}"), as_json)

    if cmd == "models":
        if action == "list":
            return emit(Result.success(svc.models_list(), command="models list"), as_json)
        if action == "show":
            return emit(Result.success(svc.models_show(args.model_id), command="models show"), as_json)
        if action == "presets":
            return emit(Result.success(svc.presets(), command="models presets"), as_json)

    if cmd == "model":
        if action == "load":
            return emit(Result.success(svc.model_load(args.model_id), command="model load"), as_json)
        if action == "unload":
            return emit(Result.success(svc.model_unload(), command="model unload"), as_json)

    if cmd == "engines":
        return emit(Result.success(svc.engines(), command="engines"), as_json)

    if cmd == "download" and action == "list":
        return emit(Result.success(svc.download_list(), command="download list"), as_json)

    if cmd == "batch":
        if action == "run":
            source = Path(args.input).expanduser()
            if not source.is_dir():
                raise ValueError(f"--batch 要求输入是目录: {source}")
            names = sorted(p for p in source.glob(args.pattern) if p.suffix.lower() in svc.IMAGE_EXTENSIONS)
            inputs = [str(p) for p in names]
            if not inputs:
                data = svc.batch_run(
                    [], mode=args.mode, output_dir=args.output_dir, resume=args.resume,
                    max_attempts=args.max_attempts, state_file=args.state_file,
                )
                return emit(Result.success(data, command="batch run"), as_json)
            data = svc.batch_run(
                inputs, mode=args.mode, output_dir=args.output_dir, resume=args.resume,
                max_attempts=args.max_attempts, state_file=args.state_file,
            )
            return emit(Result.success(data, command="batch run"), as_json)

    if cmd == "serve":
        from app.integrated_app.cli_service import system_health  # noqa: F401

        _LOG.info("拉起服务 %s:%s", args.host, args.port)
        if as_json:
            return emit(Result.failure("serve 不支持 --json（长驻进程）", "USAGE_ERROR", command="serve"), as_json)
        import uvicorn

        uvicorn.run("app.main:app", host=args.host, port=args.port, log_level="info")
        return 0

    if cmd == "system":
        if action == "status":
            data = svc.system_status()
        elif action == "health":
            data = svc.system_health()
        elif action == "gpu":
            data = svc.system_status()["gpu"]
        elif action == "config":
            data = svc.system_config()
        else:
            data = {}
        return emit(Result.success(data, command=f"system {action}"), as_json)

    raise ValueError(f"未知命令: {cmd} {action or ''}")


def _force_utf8_streams() -> None:
    """Force UTF-8 on stdout/stderr before anything is printed.

    Windows consoles default to a legacy code page (cp1252 on EN runners, cp936 on
    zh-CN hosts). Every user-facing hint here is Chinese, so writing through that
    codec raised UnicodeEncodeError and turned a normal NOT_READY/usage result into a
    traceback. UTF-8 with replacement keeps the CLI alive on any locale.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    """入口：管理 JSON 模式的 stdout 隔离生命周期，委托给 _main_impl。"""
    _force_utf8_streams()
    raw = list(sys.argv[1:] if argv is None else argv)
    meta = handle_meta_command(raw, build_parser(), prog="layered", port=8765)
    if meta is not None:
        return meta
    as_json = "--json" in raw
    if as_json:
        raw = [a for a in raw if a != "--json"]
        # 必须在导入引擎依赖之前：隔离 import 期的 stdout 污染。
        begin_json_mode()
    try:
        return _main_impl(raw, as_json)
    finally:
        if as_json:
            end_json_mode()


def _main_impl(raw: list[str], as_json: bool) -> int:
    _configure_logging(False)
    parser = build_parser()
    try:
        args = parser.parse_args(raw)
    except SystemExit as exc:
        return EXIT_USAGE_ERROR if exc.code else 0

    cmd = args.command
    action = getattr(args, "action", None)
    try:
        return _dispatch(cmd, action, args, as_json)
    except AppError as exc:
        return emit(Result.failure(exc.message, exc.code, command=f"{cmd} {action or ''}".strip()), as_json)
    except ValueError as exc:
        return emit(Result.failure(str(exc), "USAGE_ERROR", command=cmd), as_json)
    except FileNotFoundError as exc:
        return emit(Result.failure(str(exc), "NOT_READY", command=cmd), as_json)
    except Exception as exc:  # noqa: BLE001
        _LOG.exception("命令执行失败")
        return emit(Result.failure(f"{type(exc).__name__}: {exc}", "BUSINESS_ERROR", command=cmd), as_json)


if __name__ == "__main__":
    sys.exit(main())
