"""S4 引擎阻塞：CLI 前置校验 0 秒拦截 + 三态结论静态契约。

不依赖真实权重：用环境变量指向空目录模拟缺失，验证退出码 3 与安装指引。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent


def _cli_python() -> str:
    """Prefer the repo venv for local runs; fall back to the interpreter running pytest."""
    for cand in (ROOT / ".venv" / "Scripts" / "python.exe", ROOT / ".venv" / "bin" / "python"):
        if cand.exists():
            return str(cand)
    return sys.executable


PY = _cli_python()
CLI = ROOT / "app" / "integrated_app" / "cli.py"


def run(args: list[str], env: dict | None = None) -> tuple[int, dict, str]:
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    proc = subprocess.run([str(PY), str(CLI), *args], cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", env=full_env, timeout=180)
    data = json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {}
    return proc.returncode, data, proc.stderr


@pytest.fixture()
def seethrough_ready(tmp_path: Path) -> dict[str, str]:
    """让核心 seethrough READY，但四类可选能力全部缺失。

    干净的 CI checkout 里既没有 external/see-through 也没有 models/，所以这里直接合成
    preflight 所需的最小面（repo 目录 + bf16 脚本 + 两个权重 marker），而不是指向只有
    在准备过的开发机上才存在的宿主路径。
    """
    empty = tmp_path / "empty"
    empty.mkdir()
    repo = tmp_path / "see-through"
    scripts = repo / "inference" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "inference_psd.py").write_text("# stub for preflight\n", encoding="utf-8")
    for key in ("layerdiff3d", "marigold"):
        weight = tmp_path / key
        weight.mkdir()
        (weight / "model_index.json").write_text("{}\n", encoding="utf-8")
    return {
        "LAYERED_SEETHROUGH_HOME": str(repo),
        "LAYERED_SEETHROUGH_PYTHON": str(repo / ".venv" / "python.exe"),
        "LAYERED_LAYERDIFF_PATH": str(tmp_path / "layerdiff3d"),
        "LAYERED_MARIGOLD_PATH": str(tmp_path / "marigold"),
        "LAYERED_LAMA_CKPT": str(empty / "lama.ckpt"),          # TBLR 缺
        "LAYERED_SAM_BODY_PATH": str(empty / "sam"),            # SAM 缺
        "LAYERED_NF4_LAYERDIFF_PATH": str(empty / "nf4l"),      # NF4 缺
        "LAYERED_NF4_MARIGOLD_PATH": str(empty / "nf4m"),
    }


def _png(tmp_path: Path) -> Path:
    path = tmp_path / "input.png"
    Image.new("RGBA", (512, 512), (200, 100, 80, 255)).save(path, "PNG")
    return path


def test_nf4_blocked_zero_second(tmp_path: Path, seethrough_ready: dict) -> None:
    src = _png(tmp_path)
    t = time.perf_counter()
    code, data, err = run(["layers", "run", "-i", str(src), "--mode", "seethrough", "--low-vram-mode", "nf4", "--no-tblr", "--json"], seethrough_ready)
    elapsed = time.perf_counter() - t
    assert code == 3, (data, err)
    assert data["error_code"] == "OPTIONAL_CAPABILITY_UNAVAILABLE"
    assert "bitsandbytes" in data["error"] or "预量化权重" in data["error"]
    assert elapsed < 10, f"应在 0 秒拦截，实际 {elapsed:.1f}s"


def test_tblr_blocked_zero_second(tmp_path: Path, seethrough_ready: dict) -> None:
    src = _png(tmp_path)
    t = time.perf_counter()
    code, data, err = run(["layers", "run", "-i", str(src), "--mode", "seethrough", "--json"], seethrough_ready)
    elapsed = time.perf_counter() - t
    assert code == 3, (data, err)
    assert data["error_code"] == "OPTIONAL_CAPABILITY_UNAVAILABLE"
    assert "LaMa" in data["error"] or "lama" in data["error"].lower()
    assert elapsed < 10


def test_no_tblr_bypasses_optional_gate(tmp_path: Path, seethrough_ready: dict) -> None:
    """--no-tblr 应绕过 LaMa 依赖；能进入推理（可能因 GPU 占用而失败，但错误码不是可选能力阻塞）。"""
    src = _png(tmp_path)
    code, data, err = run(
        ["layers", "run", "-i", str(src), "--mode", "seethrough", "--no-tblr", "--resolution", "512", "--steps", "10", "--timeout", "60", "--json"],
        seethrough_ready,
    )
    # 不能断言成功（GPU 可能占用），但不能是 0 秒可选能力拦截
    assert data.get("error_code") != "OPTIONAL_CAPABILITY_UNAVAILABLE"


def test_qwen_out_of_scope() -> None:
    """Qwen 53.7GB 仅对比，preflight 永远 NOT_READY，不接入。"""
    from app.models_registry import ModelRegistry

    registry = ModelRegistry()
    assert registry.preflight("qwen_image_layered")["ready"] is False
    assert registry.state("qwen_image_layered") == "NOT_READY"


def test_blockswap_preflight_and_hardcode_disclosure() -> None:
    """blockswap 核心可用；上游脚本硬编码 marigold repo 的事实必须在文档中披露。"""
    from app.capabilities import capability_map
    from app.models_registry import ModelRegistry

    cap = capability_map(ModelRegistry()).get("blockswap", {})
    assert cap.get("key") == "blockswap"
    adr = (ROOT / "docs" / "ADR-CLI.md").read_text(encoding="utf-8")
    assert "blockswap" in adr
    assert "硬编码" in adr
