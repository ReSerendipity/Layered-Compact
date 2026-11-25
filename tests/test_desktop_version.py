"""版本一致性断言：主仓与桌面壳三件套必须同版本。

发版 bump 时任意一处漏改，本测试立刻红：
- 主仓 `config/models.yaml` 的 `project.version`、`app/config.py:APP_VERSION`
- 壳 `desktop/package.json` / `desktop/src-tauri/tauri.conf.json` / `desktop/src-tauri/Cargo.toml`
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from app.config import APP_VERSION

ROOT = Path(__file__).resolve().parent.parent

_VERSION_LINE = re.compile(r'(?m)^\s*version\s*=\s*"([^"]+)"')
_YAML_PROJECT_VERSION = re.compile(r'(?m)^\s{2}version:\s*([0-9]+\.[0-9]+\.[0-9]+)\s*$')
_CONFIG_APP_VERSION = re.compile(r'(?m)^APP_VERSION\s*=\s*"([^"]+)"')


def test_models_yaml_version_matches_app_config() -> None:
    yaml_match = _YAML_PROJECT_VERSION.search(
        (ROOT / "config" / "models.yaml").read_text(encoding="utf-8")
    )
    assert yaml_match, "config/models.yaml 缺少 project.version"
    assert yaml_match.group(1) == APP_VERSION

    config_match = _CONFIG_APP_VERSION.search(
        (ROOT / "app" / "config.py").read_text(encoding="utf-8")
    )
    assert config_match, "app/config.py 缺少 APP_VERSION"
    assert config_match.group(1) == APP_VERSION


def test_desktop_version_triplet_matches_main() -> None:
    desktop_pkg = json.loads((ROOT / "desktop" / "package.json").read_text(encoding="utf-8"))
    tauri_conf = json.loads(
        (ROOT / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
    )
    cargo_match = _VERSION_LINE.search(
        (ROOT / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8")
    )
    assert cargo_match, "src-tauri/Cargo.toml 缺少 version 行"

    assert desktop_pkg["version"] == APP_VERSION, "desktop/package.json 版本与主仓不一致"
    assert tauri_conf["version"] == APP_VERSION, "tauri.conf.json 版本与主仓不一致"
    assert cargo_match.group(1) == APP_VERSION, "src-tauri/Cargo.toml 版本与主仓不一致"


def test_desktop_shell_declares_same_commands() -> None:
    """build.rs AppManifest 与 main.rs generate_handler! 必须同一命令集。"""
    build_rs = (ROOT / "desktop" / "src-tauri" / "build.rs").read_text(encoding="utf-8")
    main_rs = (ROOT / "desktop" / "src-tauri" / "src" / "main.rs").read_text(encoding="utf-8")
    manifest_commands = set(re.findall(r'"([a-z_]+)"', build_rs.split("commands(&[", 1)[1].split("])", 1)[0]))
    handler_block = main_rs.split("generate_handler![", 1)[1].split("]", 1)[0]
    handler_commands = {line.strip().rstrip(",") for line in handler_block.splitlines() if line.strip().rstrip(",")}
    assert manifest_commands == handler_commands, (
        f"build.rs 与 main.rs 命令集不一致：{manifest_commands ^ handler_commands}"
    )
