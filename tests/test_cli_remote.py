"""S3 常驻服务复用契约：端口文件 / 服务发现 / 降级 / 端点映射。

不依赖真实服务进程：用 monkeypatch 模拟 HTTP 响应与端口文件。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from app.integrated_app import cli_remote as rmt

ROOT = Path(__file__).resolve().parent.parent


def _cli_python() -> str:
    """Prefer the repo venv for local runs; fall back to the interpreter running pytest."""
    for cand in (ROOT / ".venv" / "Scripts" / "python.exe", ROOT / ".venv" / "bin" / "python"):
        if cand.exists():
            return str(cand)
    return sys.executable


PY = _cli_python()
CLI = ROOT / "app" / "integrated_app" / "cli.py"


def test_discover_priority() -> None:
    """显式 URL > 环境变量 > 端口文件。"""
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.delenv(rmt.SERVER_ENV, raising=False)
        monkeypatch.setattr(rmt, "PORT_FILES", (ROOT / "nonexistent-port",))
        assert rmt.discover_server("http://explicit:1234") == "http://explicit:1234"
        assert rmt.discover_server("127.0.0.1:9999") == "http://127.0.0.1:9999"
        assert rmt.discover_server() is None

        monkeypatch.setenv(rmt.SERVER_ENV, "http://from-env:5678")
        assert rmt.discover_server() == "http://from-env:5678"
        assert rmt.discover_server("http://explicit:1234") == "http://explicit:1234"  # 显式优先

        monkeypatch.delenv(rmt.SERVER_ENV)
        port_file = ROOT / "test-server.port.tmp"
        port_file.write_text("8765", encoding="ascii")
        try:
            monkeypatch.setattr(rmt, "PORT_FILES", (port_file,))
            assert rmt.discover_server() == "http://127.0.0.1:8765"
            port_file.write_text("not-a-port", encoding="ascii")
            assert rmt.discover_server() is None  # 非法内容 → 无服务（降级路径 1）
            port_file.write_text("70000", encoding="ascii")
            assert rmt.discover_server() is None  # 越界端口
        finally:
            port_file.unlink(missing_ok=True)
    finally:
        monkeypatch.undo()


def test_available_degrades_on_error() -> None:
    """服务不可达 → available False（降级路径 1，不抛异常）。"""
    assert rmt.available("http://127.0.0.1:1") is False
    assert rmt.available(None) is False


def test_probe_rejects_wrong_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """端口被其它服务占用 → probe 拒绝（降级路径 2）。"""
    class FakeResp:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"status": "ok", "app": "SomeOtherApp"}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, path):
            return FakeResp()

    monkeypatch.setattr(rmt.httpx, "Client", FakeClient)
    with pytest.raises(rmt.RemoteError, match="不是 Layered-Compact"):
        rmt.probe("http://127.0.0.1:9999")


def test_error_code_mapping_from_http(monkeypatch: pytest.MonkeyPatch) -> None:
    """HTTP 错误 → AppError code 文案（映射表见 cli_output）。"""
    class FakeResp:
        status_code = 409
        headers = {"content-type": "application/json"}

        def json(self) -> dict:
            return {"error": {"code": "OPTIONAL_CAPABILITY_UNAVAILABLE", "message": "缺 LaMa"}}

    with pytest.raises(rmt.RemoteError, match="OPTIONAL_CAPABILITY_UNAVAILABLE"):
        rmt._check(FakeResp(), "提交任务")  # type: ignore[arg-type]


def test_port_file_written_by_desktop_launch() -> None:
    """desktop_launch.py 含端口文件写入/清理逻辑（静态契约）。"""
    text = (ROOT / "scripts" / "desktop_launch.py").read_text(encoding="utf-8")
    assert "def _port_file" in text
    assert "write_text(str(args.port)" in text
    assert ".unlink(missing_ok=True)" in text
    assert ".server_port" in (ROOT / ".gitignore").read_text(encoding="utf-8")


def test_no_remote_flag_forces_direct(tmp_path: Path) -> None:
    """--no-remote 强制直调：即使环境变量指向服务，也不走 HTTP。"""
    import os

    env = dict(os.environ)
    env["LAYERED_CLI_SERVER"] = "http://127.0.0.1:1"  # 不可达
    src = tmp_path / "input.png"
    from PIL import Image

    Image.new("RGBA", (512, 512), (200, 100, 80, 255)).save(src, "PNG")
    proc = subprocess.run(
        [str(PY), str(CLI), "layers", "run", "-i", str(src), "--resolution", "512", "--no-remote", "--json"],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", env=env, timeout=120,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    import json

    data = json.loads(proc.stdout)
    assert data["data"]["mode"] == "direct"


def test_remote_drains_when_server_unreachable(tmp_path: Path) -> None:
    """降级路径：--server 指向不可达地址 → 回落直调，行为不退化。"""
    src = tmp_path / "input.png"
    from PIL import Image

    Image.new("RGBA", (512, 512), (200, 100, 80, 255)).save(src, "PNG")
    proc = subprocess.run(
        [str(PY), str(CLI), "layers", "run", "-i", str(src), "--resolution", "512", "--server", "http://127.0.0.1:1", "--json"],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    import json

    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["data"]["mode"] == "direct"


def test_download_targets_reject_traversal_and_absolute_paths(tmp_path: Path) -> None:
    for filename in ("../escape.png", "nested/escape.png", "/absolute.png", "..\\escape.png"):
        with pytest.raises(rmt.RemoteError):
            rmt.safe_download_target(tmp_path, filename, {".png"})
    with pytest.raises(rmt.RemoteError):
        rmt.artifact_target(tmp_path, "../../artifact", "png")
    with pytest.raises(rmt.RemoteError):
        rmt.artifact_target(tmp_path, "artifact", "exe")
    assert rmt.artifact_target(tmp_path, "artifact-1", "png") == tmp_path / "artifact-1.png"


def test_remote_layer_name_is_sanitized_and_download_is_atomic(tmp_path: Path, monkeypatch) -> None:
    output = tmp_path / "out"
    monkeypatch.setattr(rmt, "available", lambda base_url: True)
    monkeypatch.setattr(rmt, "upload", lambda *args, **kwargs: {"upload_id": "u", "width": 64, "height": 64})
    monkeypatch.setattr(rmt, "submit_job", lambda *args, **kwargs: {"job_id": "job-1"})
    monkeypatch.setattr(rmt, "wait_job", lambda *args, **kwargs: {"status": "SUCCEEDED"})
    monkeypatch.setattr(rmt, "layers", lambda *args: {"layers": [{"id": "layer-1", "order": 0, "name": "../../escape"}], "layers_version": 1})

    def fake_layer_png(base_url, job_id, layer_id, target):
        target.write_bytes(b"png")
        return {"path": str(target), "bytes": 3}

    monkeypatch.setattr(rmt, "layer_png", fake_layer_png)
    result = rmt.run_action("http://unused", "layers", str(tmp_path / "input.png"), output_dir=output)
    downloaded = Path(result["data"]["layers"][0]["path"])
    assert downloaded.parent == output
    assert downloaded.name == "00_escape.png"
    assert downloaded.read_bytes() == b"png"
    assert not list(output.glob("*.tmp"))


def test_download_stream_failure_preserves_old_artifact(tmp_path: Path, monkeypatch) -> None:
    target = rmt.safe_download_target(tmp_path, "artifact.png", {".png"})
    target.write_bytes(b"old")

    class BrokenResponse:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_bytes(self, chunk_size):
            yield b"partial"
            raise OSError("connection lost")

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, *args, **kwargs):
            return BrokenResponse()

    monkeypatch.setattr(rmt, "_client", lambda *args, **kwargs: FakeClient())
    with pytest.raises(OSError, match="connection lost"):
        rmt._download_stream("http://unused", "/api/artifacts/id", target)
    assert target.read_bytes() == b"old"
    assert not list(tmp_path.glob("*.tmp"))
