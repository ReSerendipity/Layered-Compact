"""S2 CLI 契约测试：Result 信封 / 双输出 / 语义退出码 / 子命令族。

不依赖真实权重与 GPU；DEMO 模式用程序化合成，秒级完成。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from app.errors import AppError, EngineRunFailed
from app.integrated_app import cli_service as svc
from app.integrated_app.cli import build_parser
from app.pipeline.batch_store import BatchStore

ROOT = Path(__file__).resolve().parent.parent


def _cli_python() -> str:
    """Prefer the repo venv for local runs; fall back to the interpreter running pytest.

    CI runners never have `.venv`, and hard-coding it made every subprocess test die
    with WinError 2 before the CLI was even started.
    """
    for cand in (ROOT / ".venv" / "Scripts" / "python.exe", ROOT / ".venv" / "bin" / "python"):
        if cand.exists():
            return str(cand)
    return sys.executable


PY = _cli_python()
CLI = ROOT / "app" / "integrated_app" / "cli.py"


def run_cli(*argv: str, as_json: bool = True) -> tuple[int, str, str]:
    args = [str(PY), str(CLI), *argv]
    if as_json:
        args.append("--json")
    proc = subprocess.run(args, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def make_png(path: Path, size: tuple[int, int] = (512, 512)) -> Path:
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([size[0] // 6, size[1] // 6, size[0] * 5 // 6, size[1] * 5 // 6], fill=(220, 100, 80, 255))
    img.save(path, "PNG")
    return path


# --------------------------------------------------------------- P0 契约
def test_help_exit_zero() -> None:
    code, out, _ = run_cli("--help", as_json=False)
    assert code == 0
    assert "layers" in out and "composite" in out and "system" in out


def test_version() -> None:
    code, out, _ = run_cli("--version", as_json=False)
    assert code == 0
    assert "layered" in out


@pytest.mark.parametrize("argv", [("models", "list"), ("engines",), ("system", "status"), ("system", "health"), ("system", "config"), ("models", "presets")])
def test_json_envelope_ok(argv: tuple[str, ...]) -> None:
    code, out, err = run_cli(*argv)
    assert code == 0, (argv, out, err)
    data = json.loads(out)  # 严格解析：stdout 无 import 污染
    assert data["ok"] is True
    assert data["command"]
    assert "data" in data


@pytest.mark.parametrize(
    "argv,expected_code",
    [
        (("model", "load", "nonexistent"), 2),   # NOT_FOUND → USAGE_ERROR
        (("models", "show", "bogus"), 2),
        (("system", "bogus"), 2),                  # argparse 用法错误
    ],
)
def test_semantic_exit_codes(argv: tuple[str, ...], expected_code: int) -> None:
    code, out, err = run_cli(*argv)
    assert code == expected_code, (argv, out, err)
    if out.strip():
        data = json.loads(out)
        assert data["ok"] is False
        assert data["error_code"]


def test_json_flag_any_position() -> None:
    """--json 在子命令之后也要生效（argv 预提取）。"""
    code_a, out_a, _ = run_cli("--json", "models", "list", as_json=False)
    code_b, out_b, _ = run_cli("models", "list", "--json", as_json=False)
    assert code_a == code_b == 0
    assert json.loads(out_a)["ok"] is True
    assert json.loads(out_b)["ok"] is True
    assert json.loads(out_a)["data"] == json.loads(out_b)["data"]


def test_stdout_clean_in_json_mode() -> None:
    """JSON 模式 stdout 只有一行信封，日志/警告走 stderr。"""
    code, out, err = run_cli("models", "list")
    assert code == 0
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 1
    json.loads(lines[0])


# --------------------------------------------------------------- P1 五类动作
@pytest.mark.parametrize(
    "cmd,action,extra",
    [
        ("layers", "run", []),
        ("composite", "export", []),
        ("depth", "export", []),
        ("export", "run", ["--format", "png"]),
        ("artifacts", "run", []),
        ("jobs", "submit", []),
    ],
)
def test_five_actions_demo_512(cmd: str, action: str, extra: list[str], tmp_path: Path) -> None:
    src = make_png(tmp_path / "input.png")
    code, out, err = run_cli(cmd, action, "-i", str(src), "--resolution", "512", *extra)
    assert code == 0, (cmd, action, out, err)
    data = json.loads(out)
    assert data["ok"] is True
    payload = data["data"]["data"]
    if cmd == "layers":
        assert len(payload["layers"]) >= 1
        assert all(Path(item["path"]).is_file() for item in payload["layers"])
    else:
        assert payload
        paths = [v for k, v in payload.items() if k.endswith("path") or k == "path"]
        assert all(Path(p).is_file() for p in paths)


def test_psd_export_demo_512(tmp_path: Path) -> None:
    src = make_png(tmp_path / "input.png")
    code, out, err = run_cli("export", "run", "-i", str(src), "--resolution", "512", "--format", "psd")
    assert code == 0, (out, err)
    data = json.loads(out)
    payload = data["data"]["data"]
    assert payload["format"] == "psd"
    assert payload["verification"]["ok"] is True
    assert Path(payload["path"]).is_file()


# --------------------------------------------------------------- P2/P3 数据类
def test_models_show_and_presets() -> None:
    code, out, err = run_cli("models", "show", "seethrough")
    assert code == 0, (out, err)
    assert json.loads(out)["data"]["model"]["id"] == "seethrough"

    code, out, _ = run_cli("models", "presets")
    assert code == 0
    assert "8gb_nf4" in json.loads(out)["data"]["presets"]


def test_model_unload() -> None:
    code, out, err = run_cli("model", "unload")
    assert code == 0, (out, err)
    assert json.loads(out)["data"]["released"] is True


def test_download_list_has_hints() -> None:
    code, out, err = run_cli("download", "list")
    assert code == 0, (out, err)
    weights = json.loads(out)["data"]["weights"]
    assert any(w["key"] == "layerdiff" for w in weights)
    assert all("download_hint" in w for w in weights)


# --------------------------------------------------------------- P4 配置脱敏
def test_system_config_redaction() -> None:
    code, out, err = run_cli("system", "config")
    assert code == 0, (out, err)
    assert "***REDACTED***" not in out  # 当前配置无密钥字段
    assert "model_ids" in json.loads(out)["data"]


def test_batch_run(tmp_path: Path) -> None:
    for name in ("a.png", "b.png"):
        make_png(tmp_path / name)
    code, out, err = run_cli("batch", "run", "-i", str(tmp_path), "--mode", "demo")
    assert code == 0, (out, err)
    data = json.loads(out)["data"]
    assert data["succeeded"] == 2
    assert data["failed"] == 0
    assert data["batch_id"] and Path(data["state_file"]).is_file()


def test_batch_parser_exposes_retry_and_state_options() -> None:
    args = build_parser().parse_args(["batch", "run", "-i", "inputs", "--max-attempts", "5", "--state-file", "state.json"])
    assert args.max_attempts == 5
    assert args.state_file == "state.json"


def _install_fake_batch_jobs(monkeypatch, behavior):
    calls: list[tuple[str, int]] = []
    counts: dict[str, int] = {}

    def fake_jobs(source: str, **kwargs):
        counts[source] = counts.get(source, 0) + 1
        attempt = counts[source]
        calls.append((source, attempt))
        outcome = behavior(source, attempt)
        if isinstance(outcome, BaseException):
            raise outcome
        export_dir = Path(kwargs["output_dir"])
        export_dir.mkdir(parents=True, exist_ok=True)
        export = export_dir / f"job_{len(calls)}.png"
        export.write_bytes(outcome or b"fake png")
        return {"job": {"job_id": f"job-{len(calls)}"}, "export": {"path": str(export), "bytes": export.stat().st_size}}

    monkeypatch.setattr(svc, "jobs_submit", fake_jobs)
    return calls


def test_batch_mid_failure_resume_skips_only_valid_success(tmp_path: Path, monkeypatch) -> None:
    inputs = []
    for name, content in (("a.png", b"a"), ("b.png", b"b")):
        path = tmp_path / name
        path.write_bytes(content)
        inputs.append(str(path))

    def behavior(source, attempt):
        if Path(source).name == "b.png" and attempt == 1:
            return EngineRunFailed("temporary engine failure")
        return b"artifact"

    calls = _install_fake_batch_jobs(monkeypatch, behavior)
    output = tmp_path / "out"
    first = svc.batch_run(inputs, output_dir=str(output), max_attempts=1, sleep=lambda _: None)
    assert (first["succeeded"], first["failed"]) == (1, 1)

    second = svc.batch_run(inputs, output_dir=str(output), max_attempts=2, resume=True, sleep=lambda _: None)
    assert (second["succeeded"], second["failed"]) == (2, 0)
    assert second["batch_id"] == first["batch_id"]
    assert [Path(name).name for name, _ in calls].count("a.png") == 1
    assert [Path(name).name for name, _ in calls].count("b.png") == 2
    assert second["results"][0]["resumed"] is True


def test_batch_retry_limit_and_keyboard_interrupt(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "input.png"
    source.write_bytes(b"input")
    calls = _install_fake_batch_jobs(monkeypatch, lambda source, attempt: EngineRunFailed("still failing"))
    result = svc.batch_run([str(source)], output_dir=str(tmp_path / "out"), max_attempts=2, sleep=lambda _: None)
    assert result["failed"] == 1
    assert len(calls) == 2
    state = BatchStore.load(result["state_file"])
    assert state.items[0]["attempts"] == 2
    assert state.items[0]["status"] == "FAILED"

    _install_fake_batch_jobs(monkeypatch, lambda source, attempt: KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        svc.batch_run([str(source)], output_dir=str(tmp_path / "out2"), max_attempts=3, sleep=lambda _: None)
    latest = json.loads((tmp_path / "out2" / ".layered-batch" / "latest.json").read_text(encoding="utf-8"))
    interrupted = BatchStore.load(latest["state_file"])
    assert interrupted.items[0]["status"] == "INTERRUPTED"
    assert interrupted.items[0]["attempts"] == 1


def test_batch_same_stem_and_parameter_change_do_not_false_skip(tmp_path: Path, monkeypatch) -> None:
    inputs = []
    for directory, content in (("one", b"one"), ("two", b"two")):
        folder = tmp_path / directory
        folder.mkdir()
        source = folder / "same.png"
        source.write_bytes(content)
        inputs.append(str(source))
    calls = _install_fake_batch_jobs(monkeypatch, lambda source, attempt: b"artifact")
    monkeypatch.setattr(svc, "_batch_engine_fingerprint", lambda mode, low_vram_mode: {"engine": "fake"})
    output = tmp_path / "out"

    first = svc.batch_run(inputs, mode="seethrough", output_dir=str(output), seed=1, sleep=lambda _: None)
    assert first["succeeded"] == 2 and len(calls) == 2
    assert len({item["item_key"] for item in first["results"]}) == 2

    changed = svc.batch_run(inputs, mode="seethrough", output_dir=str(output), seed=2, resume=True, sleep=lambda _: None)
    assert changed["succeeded"] == 2 and len(calls) == 4
    assert changed["batch_id"] != first["batch_id"]
    assert Path(first["state_file"]).is_file()


def test_batch_resume_reruns_when_artifact_hash_changes(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "input.png"
    source.write_bytes(b"input")
    calls = _install_fake_batch_jobs(monkeypatch, lambda source, attempt: b"artifact")
    output = tmp_path / "out"
    first = svc.batch_run([str(source)], output_dir=str(output), sleep=lambda _: None)
    Path(first["results"][0]["export"]["path"]).write_bytes(b"tampered")

    second = svc.batch_run([str(source)], output_dir=str(output), resume=True, sleep=lambda _: None)
    assert second["succeeded"] == 1
    assert len(calls) == 2
    assert second["results"][0].get("resumed") is not True


@pytest.mark.parametrize(
    "code,expected_calls",
    [
        ("ENGINE_RUN_FAILED", 3),
        ("JOB_FAILED", 3),
        ("TIMEOUT", 3),
        ("MODEL_NOT_READY", 1),
        ("OPTIONAL_CAPABILITY_UNAVAILABLE", 1),
        ("VALIDATION_ERROR", 1),
    ],
)
def test_batch_retries_only_transient_codes(tmp_path: Path, monkeypatch, code: str, expected_calls: int) -> None:
    source = tmp_path / "input.png"
    source.write_bytes(b"input")

    def behavior(source, attempt):
        error = AppError("failure")
        error.code = code
        return error

    calls = _install_fake_batch_jobs(monkeypatch, behavior)
    result = svc.batch_run([str(source)], output_dir=str(tmp_path / "out"), max_attempts=3, sleep=lambda _: None)
    assert len(calls) == expected_calls
    assert result["failed"] == 1
    assert result["failures"][0]["code"] == code


def test_batch_exhausted_corrupt_artifact_does_not_stop_later_items(tmp_path: Path, monkeypatch) -> None:
    inputs = []
    for name, content in (("a.png", b"a"), ("b.png", b"b")):
        path = tmp_path / name
        path.write_bytes(content)
        inputs.append(str(path))
    calls = _install_fake_batch_jobs(monkeypatch, lambda source, attempt: b"artifact")
    output = tmp_path / "out"

    first = svc.batch_run(inputs, output_dir=str(output), max_attempts=1, sleep=lambda _: None)
    assert (first["succeeded"], first["failed"]) == (2, 0)
    Path(first["results"][0]["export"]["path"]).write_bytes(b"tampered")

    second = svc.batch_run(inputs, output_dir=str(output), max_attempts=1, resume=True, sleep=lambda _: None)

    assert (second["succeeded"], second["failed"]) == (1, 1)
    assert second["failures"][0]["input"] == inputs[0]
    assert second["failures"][0]["attempts"] == 1
    assert [Path(name).name for name, _ in calls] == ["a.png", "b.png"]
    state = BatchStore.load(second["state_file"])
    assert [item["status"] for item in state.items] == ["FAILED", "SUCCEEDED"]


def test_batch_start_attempt_error_is_isolated_to_one_item(tmp_path: Path, monkeypatch) -> None:
    inputs = []
    for name in ("a.png", "b.png"):
        path = tmp_path / name
        path.write_bytes(name.encode())
        inputs.append(str(path))
    calls = _install_fake_batch_jobs(monkeypatch, lambda source, attempt: b"artifact")
    original_start_attempt = BatchStore.start_attempt
    start_calls = 0

    def fail_first_start(self, item_key, occurrence=0):
        nonlocal start_calls
        start_calls += 1
        if start_calls == 1:
            raise ValueError("batch item retry limit reached")
        return original_start_attempt(self, item_key, occurrence)

    monkeypatch.setattr(BatchStore, "start_attempt", fail_first_start)
    result = svc.batch_run(inputs, output_dir=str(tmp_path / "out"), sleep=lambda _: None)

    assert (result["succeeded"], result["failed"]) == (1, 1)
    assert result["failures"][0]["input"] == inputs[0]
    assert [Path(name).name for name, _ in calls] == ["b.png"]


def test_batch_omitted_and_explicit_defaults_share_batch_id(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "input.png"
    source.write_bytes(b"input")
    calls = _install_fake_batch_jobs(monkeypatch, lambda source, attempt: b"artifact")
    output = tmp_path / "out"

    first = svc.batch_run([str(source)], output_dir=str(output), sleep=lambda _: None)
    second = svc.batch_run(
        [str(source)],
        output_dir=str(output),
        resume=True,
        resolution=1280,
        steps=30,
        seed=42,
        low_vram_mode="bf16",
        group_offload=False,
        depth_resolution=768,
        tblr_split=True,
        tag_preset="v3-23",
        timeout_s=900,
        sleep=lambda _: None,
    )

    assert second["batch_id"] == first["batch_id"]
    assert second["succeeded"] == 1
    assert second["results"][0]["resumed"] is True
    assert len(calls) == 1
    assert BatchStore.load(second["state_file"]).data["params"] == {
        "resolution": 1280,
        "steps": 30,
        "seed": 42,
        "low_vram_mode": "bf16",
        "group_offload": False,
        "depth_resolution": 768,
        "tblr_split": True,
        "tag_preset": "v3-23",
        "timeout_s": 900,
    }


def test_batch_seethrough_omitted_and_explicit_defaults_share_batch_id(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "input.png"
    source.write_bytes(b"input")
    calls = _install_fake_batch_jobs(monkeypatch, lambda source, attempt: b"artifact")
    monkeypatch.setattr(svc, "_batch_engine_fingerprint", lambda mode, low_vram_mode: {"engine": "fake"})
    output = tmp_path / "out"

    first = svc.batch_run([str(source)], mode="seethrough", output_dir=str(output), sleep=lambda _: None)
    second = svc.batch_run(
        [str(source)],
        mode="seethrough",
        output_dir=str(output),
        resume=True,
        resolution=1280,
        steps=30,
        seed=42,
        low_vram_mode="bf16",
        group_offload=False,
        depth_resolution=768,
        tblr_split=True,
        tag_preset="v3-23",
        timeout_s=900,
        sleep=lambda _: None,
    )

    assert first["batch_id"]
    assert second["batch_id"] == first["batch_id"]
    assert second["state_file"] == first["state_file"]
    assert second["succeeded"] == 1
    assert second["results"][0]["resumed"] is True
    assert len(calls) == 1


def test_batch_timeout_change_reuses_seethrough_batch_id(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "input.png"
    source.write_bytes(b"input")
    calls = _install_fake_batch_jobs(monkeypatch, lambda source, attempt: b"artifact")
    monkeypatch.setattr(svc, "_batch_engine_fingerprint", lambda mode, low_vram_mode: {"engine": "fake"})
    output = tmp_path / "out"

    first = svc.batch_run([str(source)], mode="seethrough", output_dir=str(output), timeout_s=10, sleep=lambda _: None)
    second = svc.batch_run(
        [str(source)], mode="seethrough", output_dir=str(output), timeout_s=20, resume=True, sleep=lambda _: None,
    )

    assert second["batch_id"] == first["batch_id"]
    assert second["results"][0]["resumed"] is True
    assert len(calls) == 1
    assert BatchStore.load(second["state_file"]).data["params"]["timeout_s"] == 20


def test_batch_demo_seed_change_reuses_success(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "input.png"
    source.write_bytes(b"input")
    calls = _install_fake_batch_jobs(monkeypatch, lambda source, attempt: b"artifact")
    output = tmp_path / "out"

    first = svc.batch_run([str(source)], output_dir=str(output), seed=1, sleep=lambda _: None)
    second = svc.batch_run([str(source)], output_dir=str(output), seed=2, resume=True, sleep=lambda _: None)

    assert second["batch_id"] == first["batch_id"]
    assert second["results"][0]["resumed"] is True
    assert len(calls) == 1
    assert BatchStore.load(second["state_file"]).data["params"]["seed"] == 2


def _start_batch_lock_holder(lock_path: Path, ready_path: Path) -> subprocess.Popen:
    script = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from app.pipeline.engine_lock import engine_lock\n"
        "with engine_lock(sys.argv[1], timeout=0):\n"
        "    Path(sys.argv[2]).write_text('ready', encoding='utf-8')\n"
        "    time.sleep(30)\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(lock_path), str(ready_path)],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 5
    while not ready_path.exists():
        if process.poll() is not None:
            raise AssertionError("batch lock holder exited before becoming ready")
        if time.monotonic() >= deadline:
            process.kill()
            process.wait(timeout=5)
            raise AssertionError("batch lock holder did not become ready")
        time.sleep(0.01)
    return process


@pytest.mark.parametrize("explicit_state", [False, True])
def test_batch_lock_conflict_is_cross_process_and_fast(tmp_path: Path, monkeypatch, explicit_state: bool) -> None:
    source = tmp_path / "input.png"
    source.write_bytes(b"input")
    calls = _install_fake_batch_jobs(monkeypatch, lambda source, attempt: b"artifact")
    output = tmp_path / "out"
    state_file = str(tmp_path / "state.json") if explicit_state else None

    first = svc.batch_run(
        [str(source)], output_dir=str(output), state_file=state_file, max_attempts=2, sleep=lambda _: None,
    )
    Path(first["results"][0]["export"]["path"]).write_bytes(b"tampered")
    if explicit_state:
        manifest_path = Path(state_file)
        lock_path = manifest_path.parent / f".{manifest_path.name}.lock"
    else:
        lock_path = output / ".layered-batch" / "batch.lock"
    ready_path = tmp_path / "lock-ready"
    holder = _start_batch_lock_holder(lock_path, ready_path)
    try:
        started = time.monotonic()
        with pytest.raises(EngineRunFailed, match="批量清单被其它进程锁定"):
            svc.batch_run(
                [str(source)], output_dir=str(output), state_file=state_file, max_attempts=2,
                resume=True, sleep=lambda _: None,
            )
        assert time.monotonic() - started < 2
        assert len(calls) == 1
        assert BatchStore.load(first["state_file"]).items[0]["attempts"] == 1
    finally:
        holder.terminate()
        try:
            holder.wait(timeout=5)
        except subprocess.TimeoutExpired:
            holder.kill()
            holder.wait(timeout=5)
        ready_path.unlink(missing_ok=True)
