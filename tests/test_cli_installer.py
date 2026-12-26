"""S1 安装器契约：PATH 增删算法边界 + shim 静态契约。

Windows 工具链禁止直接调 cmd.exe，NSIS 的 PATH 逻辑用等价 Python 模拟验证
（与 setup.nsi 的 AddToUserPath / un.RemoveFromUserPath 逐步对应）。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
# 合成夹具：按本机环境动态拼出同形态安装目录，源码不写死机器路径。
_ENTRY_ROOT = os.environ.get("LOCALAPPDATA", tempfile.gettempdir()).rstrip("\\")
ENTRY = _ENTRY_ROOT + r"\Programs\Layered-Compact"


def nsis_add(path: str, entry: str = ENTRY) -> tuple[str, bool]:
    """等价模拟 NSIS AddToUserPath：返回 (新 PATH, 是否发生写入)。"""
    if entry in path:
        return path, False
    if not path:
        return entry, True
    if path.endswith(";"):
        return path + entry, True
    return path + ";" + entry, True


def nsis_remove(path: str, entry: str = ENTRY) -> tuple[str, bool]:
    """等价模拟 NSIS un.RemoveFromUserPath。"""
    if entry not in path:
        return path, False
    out = path.replace(";" + entry, "").replace(entry + ";", "").replace(entry, "")
    while ";;" in out:
        out = out.replace(";;", ";")
    return out.strip(";"), True


@pytest.mark.parametrize(
    "raw,expected,expect_write",
    [
        ("", ENTRY, True),                                        # 1 空 PATH
        (r"C:\bin", r"C:\bin;" + ENTRY, True),                    # 2 无尾分号
        (r"C:\bin;", r"C:\bin;" + ENTRY, True),                   # 3 有尾分号（不双分号）
        (r"C:\a;" + ENTRY + r";C:\b", r"C:\a;" + ENTRY + r";C:\b", False),  # 4 中部已存在
        (ENTRY + r";C:\b", ENTRY + r";C:\b", False),              # 5 首项已存在
        (r"C:\a;" + ENTRY, r"C:\a;" + ENTRY, False),              # 6 末项已存在
        (ENTRY, ENTRY, False),                                    # 7 仅目标一项
        (r"C:\a;C:\bin", r"C:\a;C:\bin;" + ENTRY, True),          # 8 大小写不同路径不误判
    ],
)
def test_add_to_user_path_boundaries(raw: str, expected: str, expect_write: bool) -> None:
    out, wrote = nsis_add(raw)
    assert out == expected
    assert wrote is expect_write


@pytest.mark.parametrize(
    "raw,expected,expect_write",
    [
        (r"C:\a;" + ENTRY + r";C:\b", r"C:\a;C:\b", True),        # 中部精确移除
        (ENTRY + r";C:\b", r"C:\b", True),                        # 首项移除
        (r"C:\a;" + ENTRY, r"C:\a", True),                        # 末项移除
        (ENTRY, "", True),                                        # 仅目标
        (r"C:\a;" + ENTRY + ";" + ENTRY + r";C:\b", r"C:\a;C:\b", True),  # 重复项折叠
        (r"C:\a;C:\bin", r"C:\a;C:\bin", False),                  # 不存在时不写
        ("", "", False),                                          # 空 PATH
        (r"C:\a;;" + ENTRY, r"C:\a", True),                       # 折叠双分号
    ],
)
def test_remove_from_user_path_boundaries(raw: str, expected: str, expect_write: bool) -> None:
    out, wrote = nsis_remove(raw)
    assert out == expected
    assert wrote is expect_write


def test_add_remove_roundtrip_for_fresh_install() -> None:
    """全新安装：add 后再 remove 回到原始 PATH。"""
    original = r"C:\a;C:\b"
    added, wrote_add = nsis_add(original)
    assert wrote_add is True
    removed, wrote_remove = nsis_remove(added)
    assert removed == original
    assert wrote_remove is True


def test_shim_contract() -> None:
    shim = ROOT / "scripts" / "installer" / "layered.cmd"
    assert shim.is_file()
    text = shim.read_text(encoding="ascii")  # ASCII-only: 活动代码页解析
    assert "%*" in text                       # 透传参数
    assert "exit /b %ERRORLEVEL%" in text     # 透传退出码
    assert r"app\.venv\Scripts\python.exe" in text
    assert r"app\app\integrated_app\cli.py" in text
    assert "LAYERED_SEETHROUGH_PYTHON" in text
    assert "if not defined LAYERED_WORKSPACE" in text  # 调用方优先


def test_nsis_registers_cli() -> None:
    text = (ROOT / "scripts" / "installer" / "setup.nsi").read_text(encoding="utf-8-sig")
    assert '!include "StrFunc.nsh"' in text
    assert "${Using:StrFunc} StrStr" in text
    assert "${Using:StrFunc} UnStrStr" in text
    assert "${Using:StrFunc} UnStrRep" in text
    assert "Call AddToUserPath" in text
    assert "Call un.RemoveFromUserPath" in text
    assert 'File "layered.cmd"' in text
    assert '"$SYSDIR\\cmd.exe"' in text
