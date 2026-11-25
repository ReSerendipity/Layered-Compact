"""Optional See-Through capability probes.

The core READY gate only covers the bf16 path (repo + ``inference_psd.py`` +
LayerDiff/Marigold weights).  TBLR, SAM body parsing, NF4 and block swap each
need extra weights or a runtime.  They are probed separately so a missing
optional piece is never reported as a core See-Through failure and never
silently presented as usable.

All probes are filesystem/environment checks only; nothing here imports torch
or downloads a weight.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from app.config import env_path

LAMA_FILE = "lama_large_512px.ckpt"


def _torch_hub_checkpoint_dirs() -> list[Path]:
    dirs: list[Path] = []
    torch_home = os.environ.get("TORCH_HOME", "").strip()
    if torch_home:
        dirs.append(Path(torch_home).expanduser() / "hub" / "checkpoints")
    dirs.append(Path.home() / ".cache" / "torch" / "hub" / "checkpoints")
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        dirs.append(Path(local) / "torch" / "hub" / "checkpoints")
    unique: list[Path] = []
    seen: set[str] = set()
    for directory in dirs:
        key = str(directory).lower()
        if key not in seen:
            seen.add(key)
            unique.append(directory)
    return unique


def _site_package_dirs(python_exe: str) -> list[Path]:
    exe = python_exe
    if not Path(exe).is_absolute():
        exe = shutil.which(exe) or ""
    if not exe:
        return []
    base = Path(exe).parent.parent
    candidates = [base / "Lib" / "site-packages"]
    lib = base / "lib"
    if lib.is_dir():
        candidates.extend(sorted(lib.glob("python3*/site-packages")))
    return candidates


def _package_present(python_exe: str, package: str) -> tuple[bool, list[str]]:
    checked: list[str] = []
    for site in _site_package_dirs(python_exe):
        target = site / package
        checked.append(str(target))
        if target.exists():
            return True, checked
    resolved = shutil.which(python_exe) if not Path(python_exe).is_absolute() else python_exe
    if resolved and Path(resolved).resolve() == Path(sys.executable).resolve():
        checked.append(f"<当前解释器 importlib: {package}>")
        try:
            if importlib.util.find_spec(package) is not None:
                return True, checked
        except (ImportError, ValueError):
            pass
    if not checked:
        checked.append(f"<无法定位解释器: {python_exe}>")
    return False, checked


def _weight_state(registry, key: str) -> dict[str, Any]:
    spec = registry.config_for("seethrough")["weights"][key]
    path = registry.weight_path("seethrough", key)
    marker = spec.get("required_marker")
    if marker:
        present = (path / marker).is_file()
    else:
        present = path.is_dir() and any(path.iterdir())
    return {"key": key, "path": str(path), "present": bool(present)}


def _script_path(registry, script_key: str) -> Path:
    return registry.repo_dir() / registry.seethrough_scripts()[script_key]


def _capability(
    *,
    key: str,
    label: str,
    missing: list[dict[str, Any]],
    checked: list[str],
    available_reason: str,
    spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    available = not missing
    reason = available_reason if available else "；".join(item.get("hint", item["item"]) for item in missing)
    return {
        "key": key,
        "label": label,
        "optional": True,
        "available": available,
        "state": "AVAILABLE" if available else "BLOCKED",
        "reason": reason,
        "missing": missing,
        "checked": checked,
        "real_run_verified": False,
        "request_flag": (spec or {}).get("flag"),
    }


def _probe_tblr(registry, spec: dict[str, Any]) -> dict[str, Any]:
    lama = spec.get("lama", {})
    explicit = env_path(lama.get("env"))
    checked: list[str] = []
    present = False
    if explicit is not None:
        checked.append(str(explicit))
        present = explicit.is_file()
    else:
        for directory in _torch_hub_checkpoint_dirs():
            candidate = directory / lama.get("file", LAMA_FILE)
            checked.append(str(candidate))
            if candidate.is_file():
                present = True
                break
    missing: list[dict[str, Any]] = []
    if not present:
        missing.append(
            {
                "item": "weights.lama_inpaint",
                "path": checked[0] if checked else "",
                "hint": (
                    f"下载 {lama.get('repo')} 的 {lama.get('file', LAMA_FILE)} 到 torch hub 缓存，"
                    "或设置 LAYERED_LAMA_CKPT 指向本地 checkpoint"
                ),
            }
        )
    return _capability(
        key="tblr_split",
        label=spec.get("label", "左右细分（TBLR）"),
        missing=missing,
        checked=checked,
        available_reason="LaMa checkpoint 已就位；TBLR 路径未做真实回归",
        spec=spec,
    )


def _probe_sam(registry, spec: dict[str, Any]) -> dict[str, Any]:
    weight = _weight_state(registry, spec.get("weight_key", "sam_body"))
    missing: list[dict[str, Any]] = []
    checked = [weight["path"]]
    if not weight["present"]:
        missing.append(
            {
                "item": f"weights.{weight['key']}",
                "path": weight["path"],
                "hint": "下载 24yearsold/l2d_sam_iter2 到该目录（可选能力，不阻塞核心 READY）",
            }
        )
    entry = registry.repo_dir() / spec.get("entry_script", "inference/scripts/parse_live2d.py")
    checked.append(str(entry))
    if not entry.is_file():
        missing.append({"item": "script.sam_entry", "path": str(entry), "hint": "官方仓库缺少 parse_live2d.py，SAM 入口不可用"})
    python_exe = registry.python_executable()
    packages = spec.get("packages", [])
    for package in packages:
        ok, paths = _package_present(python_exe, package)
        checked.extend(paths)
        if not ok:
            missing.append(
                {
                    "item": f"runtime.{package}",
                    "path": paths[0] if paths else "",
                    "hint": f"官方 SAM 解析环境缺少 {package}（需按上游 requirements-inference-mmdet/sam2 安装）",
                }
            )
    return _capability(
        key="sam_body",
        label=spec.get("label", "SAM 身体部位解析"),
        missing=missing,
        checked=checked,
        available_reason="SAM 权重、入口脚本与运行时均已就位；未做真实回归",
        spec=spec,
    )


def _probe_nf4(registry, spec: dict[str, Any]) -> dict[str, Any]:
    missing: list[dict[str, Any]] = []
    checked: list[str] = []
    for weight_key in spec.get("weight_keys", ["nf4_layerdiff", "nf4_marigold"]):
        weight = _weight_state(registry, weight_key)
        checked.append(weight["path"])
        if not weight["present"]:
            spec_weight = registry.config_for("seethrough")["weights"][weight_key]
            missing.append(
                {
                    "item": f"weights.{weight_key}",
                    "path": weight["path"],
                    "hint": f"NF4 需要预量化权重 {spec_weight.get('repo')}（bf16 权重不能替代）",
                }
            )
    python_exe = registry.python_executable()
    for package in spec.get("packages", ["bitsandbytes"]):
        ok, paths = _package_present(python_exe, package)
        checked.extend(paths)
        if not ok:
            missing.append(
                {
                    "item": f"runtime.{package}",
                    "path": paths[0] if paths else "",
                    "hint": f"NF4 需要官方环境安装 {package}（requirements-inference-bnb.txt），当前解释器未安装",
                }
            )
    script = _script_path(registry, spec.get("script_key", "nf4"))
    checked.append(str(script))
    if not script.is_file():
        missing.append({"item": "script.nf4", "path": str(script), "hint": "官方仓库缺少 inference_psd_quantized.py"})
    return _capability(
        key="nf4",
        label=spec.get("label", "NF4 8GB 路径"),
        missing=missing,
        checked=checked,
        available_reason="NF4 预量化权重、bitsandbytes 与官方脚本已就位；未做真实回归",
        spec=spec,
    )


def _probe_blockswap(registry, spec: dict[str, Any]) -> dict[str, Any]:
    missing: list[dict[str, Any]] = []
    checked: list[str] = []
    for weight_key in spec.get("weight_keys", ["layerdiff", "marigold"]):
        weight = _weight_state(registry, weight_key)
        checked.append(weight["path"])
        if not weight["present"]:
            missing.append(
                {
                    "item": f"weights.{weight_key}",
                    "path": weight["path"],
                    "hint": "block swap 复用 bf16 权重；该权重缺失时核心 See-Through 同样未就绪",
                }
            )
    script = _script_path(registry, spec.get("script_key", "blockswap"))
    checked.append(str(script))
    if not script.is_file():
        missing.append({"item": "script.blockswap", "path": str(script), "hint": "官方仓库缺少 inference_psd_blockswap.py"})
    return _capability(
        key="blockswap",
        label=spec.get("label", "block swap 8GB 路径"),
        missing=missing,
        checked=checked,
        available_reason="官方 blockswap 脚本与 bf16 权重已就位；8GB 档未做真实回归",
        spec=spec,
    )


def probe_optional_capabilities(registry) -> list[dict[str, Any]]:
    """Return one honest record per optional capability, core gate untouched."""
    specs = registry.config_for("seethrough").get("optional_capabilities", {})
    probes = {
        "tblr_split": _probe_tblr,
        "sam_body": _probe_sam,
        "nf4": _probe_nf4,
        "blockswap": _probe_blockswap,
    }
    result: list[dict[str, Any]] = []
    for key, probe in probes.items():
        result.append(probe(registry, specs.get(key, {})))
    return result


def capability_map(registry) -> dict[str, dict[str, Any]]:
    return {item["key"]: item for item in probe_optional_capabilities(registry)}
