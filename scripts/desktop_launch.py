"""桌面壳启动入口：接收 --host/--port，启动现有 FastAPI 服务。

与 Tauri 壳的双向契约：
- `--host` / `--port` 必填（端口由壳先绑定 127.0.0.1:0 抓空闲端口后传入，脚本不再探测）。
- 开头打印一行 `监听端口: N`，作为装后动态端口的唯一日志锚点。
- 不调用 `webbrowser.open`（WebView 即浏览器），也不做 pip 安装（runtime/venv 随包）。
- stdout/stderr 由壳重定向到 `logs/desktop_python_*.log`。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def _print_runtime_paths(app_root: Path) -> None:
    print(f"[Layered-Compact] 应用目录：{app_root}", flush=True)
    print(
        "[Layered-Compact] 工作区："
        + os.environ.get("LAYERED_WORKSPACE", str(app_root / "workspace")),
        flush=True,
    )
    print(
        "[Layered-Compact] 官方仓库："
        + os.environ.get("LAYERED_SEETHROUGH_HOME", str(app_root / "external" / "see-through")),
        flush=True,
    )
    print(
        "[Layered-Compact] 推理解释器："
        + os.environ.get("LAYERED_SEETHROUGH_PYTHON", "python"),
        flush=True,
    )
    for key in ("LAYERED_LAYERDIFF_PATH", "LAYERED_MARIGOLD_PATH"):
        print(f"[Layered-Compact] {key}={os.environ.get(key, '(默认 app/models)')}", flush=True)


def _port_file(app_root: Path) -> Path:
    """常驻服务端口文件：纯数字 + 启动写入 / 退出清理，供 CLI 自动发现。"""
    return app_root / ".server_port"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Layered-Compact 桌面壳后端启动器")
    parser.add_argument("--host", required=True, help="监听地址（壳固定传 127.0.0.1）")
    parser.add_argument("--port", required=True, type=int, help="监听端口（由壳预分配）")
    args = parser.parse_args(argv)

    app_root = Path(__file__).resolve().parent.parent
    if str(app_root) not in sys.path:
        sys.path.insert(0, str(app_root))

    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

    # 先打印端口锚点：即使后续导入/加载模型失败，壳也能在日志里定位本次端口。
    print(f"监听端口: {args.port}", flush=True)
    _print_runtime_paths(app_root)

    # S3：写入端口文件供 CLI 自动发现（纯数字；退出时清理）。
    port_file = _port_file(app_root)
    try:
        port_file.write_text(str(args.port), encoding="ascii")
    except OSError as exc:
        print(f"[Layered-Compact] 警告：端口文件写入失败（{exc}），CLI 需用 --server 显式指定。", file=sys.stderr, flush=True)

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(
            f"[Layered-Compact] 警告：正在监听 {args.host}，服务将对网络可达；桌面壳只会传 127.0.0.1。",
            file=sys.stderr,
            flush=True,
        )

    try:
        import uvicorn

        from app.main import app
    except Exception as exc:  # noqa: BLE001 - 打包 runtime 缺依赖时必须明确失败
        print(f"[Layered-Compact] 启动失败：导入依赖异常（{exc}）", file=sys.stderr, flush=True)
        return 2

    try:
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    finally:
        # 只在内容仍是本次端口时清理，避免误删另一个后来者的端口文件。
        try:
            if port_file.read_text(encoding="ascii").strip() == str(args.port):
                port_file.unlink(missing_ok=True)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
