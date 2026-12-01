from __future__ import annotations

import io
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from app.adapters.seethrough import SeeThroughAdapter
from app.errors import EngineRunFailed
from app.pipeline.engine_lock import engine_lock
from app.pipeline.jobs import Job, JobTimeout, ProgressReporter
from app.pipeline.layers import create_layer_from_image
from app.pipeline.psd_export import export_psd


def test_read_psd_returns_layers_and_canvas(tmp_path: Path) -> None:
    size = (180, 140)
    source_dir = tmp_path / "src"
    layers = []
    for order, (box, name) in enumerate((([10, 10, 90, 90], "back hair"), ([60, 40, 160, 130], "face"))):
        image = Image.new("RGBA", size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.ellipse(box, fill=(30 + order * 90, 120, 160, 255))
        layers.append(create_layer_from_image(image, name, source_dir, order=order))
    psd_path = tmp_path / "sample.psd"
    export_psd(psd_path, layers, size)

    read_layers, depth_psd, canvas = SeeThroughAdapter(registry=None)._read_psd(  # type: ignore[arg-type]
        psd_path, tmp_path / "out"
    )

    assert canvas == size
    assert depth_psd is None
    assert [layer.name for layer in read_layers] == ["back hair", "face"]
    assert read_layers[0].left == 10 and read_layers[0].top == 10


def test_engine_env_puts_common_on_pythonpath(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "see-through"
    (repo / "common").mkdir(parents=True)
    monkeypatch.setenv("PYTHONPATH", os.path.join(tmp_path, "existing"))

    env = SeeThroughAdapter._engine_env(repo)

    parts = env["PYTHONPATH"].split(os.pathsep)
    assert parts[0] == str(repo / "common")
    assert parts[1] == os.path.join(tmp_path, "existing")
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PYTHONUNBUFFERED"] == "1"


def test_engine_env_without_preexisting_pythonpath(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "see-through"
    (repo / "common").mkdir(parents=True)
    monkeypatch.delenv("PYTHONPATH", raising=False)

    env = SeeThroughAdapter._engine_env(repo)

    assert env["PYTHONPATH"] == str(repo / "common")


class _FakeRegistry:
    def __init__(self, repo: Path):
        self.repo = repo

    def preflight(self, model_id):
        return {"ready": True, "missing": [], "repo_dir": str(self.repo)}

    def seethrough_scripts(self):
        return {"bf16": "inference.py"}

    def python_executable(self):
        return sys.executable

    def weight_path(self, model_id, key):
        return self.repo / "weights" / key


class _FakeProcess:
    def __init__(self):
        self.stdout = io.StringIO("psd saved\n")
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9


def _reporter(tmp_path: Path):
    job = Job(
        id="job", mode="seethrough", status="RUNNING", progress=0, stage="test", message="",
        image_path=tmp_path / "in.png", reference_path=None, canvas_size=(64, 64),
        work_dir=tmp_path, params={},
    )
    return ProgressReporter(job, time.monotonic() + 10)


def _ready_adapter(tmp_path: Path, process: _FakeProcess, monkeypatch, probe):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "inference.py").write_text("# fake\n", encoding="utf-8")
    adapter = SeeThroughAdapter(_FakeRegistry(repo), vram_probe=probe)  # type: ignore[arg-type]
    monkeypatch.setattr(adapter, "_guard_optional_capabilities", lambda mode, params: None)
    monkeypatch.setattr("app.adapters.seethrough.subprocess.Popen", lambda *args, **kwargs: process)
    return adapter


def test_vram_insufficiency_hard_fails_before_popen(tmp_path: Path, monkeypatch) -> None:
    process = _FakeProcess()
    adapter = _ready_adapter(tmp_path, process, monkeypatch, lambda: {"total_gib": 15.0, "free_gib": 9.0})
    with pytest.raises(EngineRunFailed, match="显存不足"):
        adapter.run(tmp_path / "in.png", tmp_path / "engine", tmp_path / "layers", {"resolution": 1280, "tblr_split": False}, _reporter(tmp_path))
    assert process.returncode is None
    assert process.terminated is False


def test_vram_probe_failure_is_actionable_and_fatal(tmp_path: Path) -> None:
    adapter = SeeThroughAdapter(_FakeRegistry(tmp_path), vram_probe=lambda: (_ for _ in ()).throw(OSError("no gpu")))  # type: ignore[arg-type]
    with pytest.raises(EngineRunFailed, match="显存探针"):
        adapter._check_vram(512, "bf16")


def test_log_open_failure_never_starts_child(tmp_path: Path, monkeypatch) -> None:
    process = _FakeProcess()
    adapter = _ready_adapter(tmp_path, process, monkeypatch, lambda: {"total_gib": 24.0, "free_gib": 24.0})
    real_open = Path.open

    def selective_open(self, *args, **kwargs):
        if self.name == "engine.log":
            raise OSError("cannot open log")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", selective_open)
    with pytest.raises(OSError, match="cannot open log"):
        adapter.run(tmp_path / "in.png", tmp_path / "engine", tmp_path / "layers", {"resolution": 512, "tblr_split": False}, _reporter(tmp_path))
    assert process.returncode is None
    assert process.terminated is False


def test_log_write_failure_terminates_fake_child(tmp_path: Path, monkeypatch) -> None:
    process = _FakeProcess()
    adapter = _ready_adapter(tmp_path, process, monkeypatch, lambda: {"total_gib": 24.0, "free_gib": 24.0})

    class BadLog:
        def write(self, value):
            raise OSError("disk full")

        def flush(self):
            return None

        def close(self):
            return None

    real_open = Path.open

    def selective_open(self, *args, **kwargs):
        if self.name == "engine.log":
            return BadLog()
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", selective_open)
    with pytest.raises(OSError, match="disk full"):
        adapter.run(tmp_path / "in.png", tmp_path / "engine", tmp_path / "layers", {"resolution": 512, "tblr_split": False}, _reporter(tmp_path))
    assert process.terminated is True
    assert process.returncode is not None


def test_psd_parse_respects_reporter_timeout(tmp_path: Path) -> None:
    size = (64, 48)
    layer = create_layer_from_image(Image.new("RGBA", size, (10, 20, 30, 255)), "layer", tmp_path / "src")
    path = tmp_path / "sample.psd"
    export_psd(path, [layer], size)

    class TimeoutReporter:
        def __init__(self):
            self.calls = 0

        def check(self):
            self.calls += 1
            if self.calls >= 4:
                raise JobTimeout()

    with pytest.raises(JobTimeout):
        SeeThroughAdapter(registry=None)._read_psd(path, tmp_path / "out", reporter=TimeoutReporter())  # type: ignore[arg-type]


def test_unload_is_explicitly_in_process_only() -> None:
    result = SeeThroughAdapter(registry=None).unload()  # type: ignore[arg-type]
    assert result["released"] is True
    assert result["in_process_only"] is True


@pytest.mark.parametrize(
    ("platform_name", "state_env", "state_dir"),
    [
        ("win32", "LOCALAPPDATA", "local-app-data"),
        ("linux", "XDG_STATE_HOME", "xdg-state"),
        ("linux", None, "home/.local/state"),
    ],
)
def test_default_engine_lock_is_shared_across_workspaces(
    tmp_path: Path, monkeypatch, platform_name: str, state_env: str | None, state_dir: str,
) -> None:
    monkeypatch.setattr("app.pipeline.engine_lock.sys.platform", platform_name)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    if state_env is None:
        monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    else:
        monkeypatch.setenv(state_env, str(tmp_path / state_dir))
    monkeypatch.delenv("LAYERED_ENGINE_LOCK", raising=False)

    expected = (tmp_path / state_dir / "layered-compact" / "engine.lock").resolve()
    paths = []
    for workspace_name in ("workspace-a", "workspace-b"):
        monkeypatch.setenv("LAYERED_WORKSPACE", str(tmp_path / workspace_name))
        with engine_lock() as lock_path:
            paths.append(lock_path)

    assert paths == [expected, expected]


def test_cross_process_engine_lock_mutually_excludes(tmp_path: Path) -> None:
    lock_path = tmp_path / ".engine.lock"
    ready = tmp_path / "ready"
    release = tmp_path / "release"
    code = (
        "import sys,time\n"
        "from pathlib import Path\n"
        "from app.pipeline.engine_lock import engine_lock\n"
        f"with engine_lock({str(lock_path)!r}):\n"
        f"    Path({str(ready)!r}).write_text('ready')\n"
        f"    while not Path({str(release)!r}).exists(): time.sleep(0.02)\n"
    )
    child = subprocess.Popen([sys.executable, "-c", code], cwd=str(Path(__file__).resolve().parent.parent), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready.exists(), "child failed to acquire lock"
        with pytest.raises(EngineRunFailed, match="超时"):
            with engine_lock(lock_path, timeout=0.1):
                pass
    finally:
        release.write_text("go", encoding="utf-8")
        stdout, stderr = child.communicate(timeout=10)
        assert child.returncode == 0, (stdout, stderr)
