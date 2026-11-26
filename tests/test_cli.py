"""S2 CLI 契约测试：Result 信封 / 双输出 / 语义退出码 / 子命令族。

不依赖真实权重与 GPU；DEMO 模式用程序化合成，秒级完成。
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / ".venv" / "Scripts" / "python.exe"
CLI = ROOT / "app" / "integrated_app" / "cli.py"


def run_cli(*argv: str, as_json: bool = True) -> tuple[int, str, str]:
    args = [str(PY), str(CLI), *argv]
    if as_json:
        args.append("--json")
    proc = subprocess.run(args, cwd=str(ROOT), capture_output=True, text=True, timeout=120)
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
