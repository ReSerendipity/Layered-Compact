"""Subprocess bridge to the official See-Through repository.

Nothing from upstream is vendored.  The user clones the Apache-2.0 repository
and downloads the weights; this adapter only invokes the official
``inference_psd*.py`` scripts with local model paths, parses the resulting PSD
and turns its pixel layers into Layered layers.

The path is intentionally exercised only when all preflight checks pass.  With
no weights the adapter raises MODEL_NOT_READY instead of silently pretending to
decompose.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
from psd_tools import PSDImage

from app.capabilities import capability_map
from app.errors import CapabilityUnavailable, EngineRunFailed, ModelNotReady, ValidationError
from app.models_registry import ModelRegistry
from app.pipeline.engine_lock import engine_lock
from app.pipeline.jobs import ProgressReporter
from app.pipeline.layers import Layer, create_layer_from_image

STAGE_KEYWORDS = (
    ("running layerdiff", (35, "layerdiff", "LayerDiff 3D 拆层中")),
    ("running marigold", (65, "marigold", "Marigold 深度估计中")),
    ("psd saved", (92, "psd", "PSD 已写出，正在读取图层")),
)

# Per-mode upstream script contract.  The three official scripts do not share
# an argv: the quantized and blockswap scripts use --num_inference_steps and the
# blockswap script hardcodes the depth repo (no --repo_id_depth).  Passing the
# bf16 argv to them fails in argparse, so each mode declares its own whitelist.
MODE_COMMANDS: dict[str, dict[str, Any]] = {
    "bf16": {
        "script": "bf16",
        "steps_flag": "--inference_steps",
        "repos": ("layerdiff", "marigold"),
        "group_offload_flag": True,
        "extra": (),
    },
    "group_offload": {
        "script": "group_offload",
        "steps_flag": "--inference_steps",
        "repos": ("layerdiff", "marigold"),
        "group_offload_flag": True,
        "extra": (),
    },
    "nf4": {
        "script": "nf4",
        "steps_flag": "--num_inference_steps",
        "repos": ("nf4_layerdiff", "nf4_marigold"),
        "group_offload_flag": False,
        "extra": ("--quant_mode", "nf4"),
    },
    "blockswap": {
        "script": "blockswap",
        "steps_flag": "--num_inference_steps",
        "repos": ("layerdiff",),
        "group_offload_flag": False,
        "extra": (),
    },
}


def probe_vram() -> dict[str, float]:
    """Return total/free GPU memory in GiB without importing torch."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total,memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        line = result.stdout.strip().splitlines()[0]
        total_raw, free_raw = line.split(",", 1)
        return {"total_gib": float(total_raw) / 1024.0, "free_gib": float(free_raw) / 1024.0}
    except (OSError, IndexError, ValueError, subprocess.SubprocessError) as exc:
        raise EngineRunFailed(
            "无法探测 NVIDIA 显存；已拒绝启动真实引擎",
            details={"error": str(exc), "hint": "安装/修复 nvidia-smi，并确认 GPU 对当前用户可见"},
        ) from exc


def required_vram_gib(resolution: int, low_vram_mode: str) -> float:
    if low_vram_mode in ("nf4", "blockswap"):
        return 8.0
    return {512: 10.5, 768: 11.5, 1024: 14.0, 1280: 16.0}.get(int(resolution), 16.0)


class SeeThroughAdapter:
    def __init__(self, registry: ModelRegistry, *, vram_probe=None):
        self.registry = registry
        self.state = "NOT_READY"
        # Injectable so tests never need a GPU or nvidia-smi.
        self._vram_probe = vram_probe or probe_vram

    # ---------------------------------------------------------------- preflight
    def preflight(self) -> dict:
        return self.registry.preflight("seethrough")

    # -------------------------------------------------------------------- run
    def run(
        self,
        input_path: Path,
        out_dir: Path,
        layer_dir: Path,
        params: dict,
        reporter: ProgressReporter,
    ) -> dict:
        preflight = self.preflight()
        if not preflight.get("ready"):
            raise ModelNotReady(
                "See-Through 未就绪：官方仓库或权重缺失",
                details={"missing": preflight.get("missing", [])},
            )
        repo = Path(preflight["repo_dir"])
        scripts = self.registry.seethrough_scripts()
        mode = params.get("low_vram_mode", "bf16")
        if mode not in scripts or mode not in MODE_COMMANDS:
            raise ValidationError(f"未知显存模式: {mode}")
        script = repo / scripts[mode]
        if not script.is_file():
            raise ModelNotReady(
                f"缺少官方脚本: {script}",
                details={"missing": [{"item": "script", "path": str(script)}]},
            )
        self._guard_optional_capabilities(mode, params)
        weight_paths = self._weight_paths(mode)
        out_dir.mkdir(parents=True, exist_ok=True)
        layer_dir.mkdir(parents=True, exist_ok=True)

        command = self.build_command(
            python_executable=self.registry.python_executable(),
            script=script,
            mode=mode,
            input_path=input_path,
            out_dir=out_dir,
            params=params,
            weight_paths=weight_paths,
        )

        reporter.update(20, "engine_start", f"启动官方脚本: {script.name} ({mode})")
        reporter.check()
        env = self._engine_env(repo)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        engine_log = out_dir / "engine.log"
        tail: list[str] = []
        process: subprocess.Popen | None = None
        log_handle = None
        reader: threading.Thread | None = None

        try:
            # The lock covers log creation, Popen and the complete child lifetime.
            with engine_lock(reporter=reporter):
                self._check_vram(int(params.get("resolution", 1280)), mode)
                log_handle = engine_log.open("w", encoding="utf-8", errors="replace")
                try:
                    process = subprocess.Popen(
                        command,
                        cwd=str(repo),
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        bufsize=1,
                        env=env,
                        creationflags=creationflags,
                    )
                except OSError as exc:
                    raise ModelNotReady(
                        f"无法启动官方脚本解释器: {command[0]}",
                        details={"error": str(exc), "hint": "设置 LAYERED_SEETHROUGH_PYTHON 为官方环境 Python"},
                    ) from exc

                line_queue: queue.Queue[str | None] = queue.Queue()

                def pump() -> None:
                    assert process is not None and process.stdout is not None
                    try:
                        for line in iter(process.stdout.readline, ""):
                            line_queue.put(line)
                    finally:
                        line_queue.put(None)

                reader = threading.Thread(target=pump, daemon=True)
                reader.start()
                while True:
                    reporter.check()
                    try:
                        item = line_queue.get(timeout=0.2)
                    except queue.Empty:
                        if process.poll() is not None:
                            break
                        continue
                    if item is None:
                        break
                    log_handle.write(item)
                    log_handle.flush()
                    line = item.rstrip()
                    if line:
                        tail.append(line)
                        if len(tail) > 80:
                            tail.pop(0)
                        lowered = line.lower()
                        for keyword, (progress, stage, message) in STAGE_KEYWORDS:
                            if keyword in lowered:
                                reporter.update(progress, stage, message)
                                break
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self._terminate(process)
                    raise EngineRunFailed(
                        "官方 See-Through 脚本退出超时，已终止子进程",
                        details={"tail": tail[-30:]},
                    )
                reporter.check()
        finally:
            # This runs for cancellation, timeout, log errors and parse errors.
            if process is not None:
                self._terminate(process)
            if reader is not None:
                reader.join(timeout=0.2)
            if log_handle is not None:
                log_handle.close()

        assert process is not None
        if process.returncode != 0:
            raise EngineRunFailed(
                "官方 See-Through 脚本执行失败",
                details={"returncode": process.returncode, "tail": tail[-30:]},
            )

        reporter.check()
        psd_path = self._find_psd(out_dir, input_path.stem)
        reporter.update(88, "psd_parse", f"读取 PSD: {psd_path.name}")
        reporter.check()
        layers, depth_psd, canvas = self._read_psd(psd_path, layer_dir, reporter=reporter)
        reporter.check()
        if not layers:
            raise EngineRunFailed(
                "官方 PSD 中没有可读取的像素图层",
                details={"psd": str(psd_path), "tail": tail[-20:]},
            )
        return {
            "layers": layers,
            "canvas": [int(canvas[0]), int(canvas[1])],
            "psd_path": str(psd_path),
            "depth_psd": str(depth_psd) if depth_psd else None,
            "engine_log": str(engine_log),
            "stdout_tail": tail[-20:],
        }

    def _check_vram(self, resolution: int, mode: str) -> None:
        required = required_vram_gib(resolution, mode)
        try:
            values = self._vram_probe()
            total = float(values["total_gib"])
            free = float(values["free_gib"])
        except EngineRunFailed:
            raise
        except Exception as exc:  # noqa: BLE001 - probe boundary must fail closed
            raise EngineRunFailed(
                "显存探针返回无效数据；已拒绝启动真实引擎",
                details={"error": str(exc), "hint": "检查 nvidia-smi 是否可用"},
            ) from exc
        if total < required or free < required:
            raise EngineRunFailed(
                f"显存不足：{mode} {resolution}px 需要 total/free 均不少于 {required:g}GiB，"
                f"当前 total={total:.2f}GiB free={free:.2f}GiB",
                details={"required_gib": required, "total_gib": total, "free_gib": free},
            )

    def unload(self) -> dict:
        # This cannot and must not claim to terminate an independently running child.
        return {"released": True, "in_process_only": True, "mode": "subprocess", "state": "READY"}

    # ---------------------------------------------------------------- command
    @staticmethod
    def build_command(
        *,
        python_executable: str,
        script: Path,
        mode: str,
        input_path: Path,
        out_dir: Path,
        params: dict,
        weight_paths: dict[str, Path],
    ) -> list[str]:
        """Build the official argv for one mode, with no flag the script lacks."""
        spec = MODE_COMMANDS[mode]
        command = [
            python_executable,
            str(script),
            "--srcp",
            str(input_path),
            "--save_to_psd",
            "--save_dir",
            str(out_dir),
            "--resolution",
            str(int(params.get("resolution", 1280))),
            spec["steps_flag"],
            str(int(params.get("steps", 30))),
            "--seed",
            str(int(params.get("seed", 42))),
            "--resolution_depth",
            str(int(params.get("depth_resolution", 768))),
        ]
        for key in spec["repos"]:
            if key not in weight_paths:
                continue
            flag = "--repo_id_layerdiff" if key.endswith("layerdiff") else "--repo_id_depth"
            command.extend([flag, str(weight_paths[key])])
        command.extend(spec["extra"])
        if params.get("tblr_split", True):
            command.append("--tblr_split")
        if spec["group_offload_flag"] and (mode == "group_offload" or params.get("group_offload")):
            command.append("--group_offload")
        return command

    def _weight_paths(self, mode: str) -> dict[str, Path]:
        keys = MODE_COMMANDS[mode]["repos"]
        return {key: self.registry.weight_path("seethrough", key) for key in keys}

    def _guard_optional_capabilities(self, mode: str, params: dict) -> None:
        caps = capability_map(self.registry)
        requested = []
        if params.get("tblr_split", True):
            requested.append("tblr_split")
        if mode in ("nf4", "blockswap"):
            requested.append(mode)
        blocked = [caps[key] for key in requested if key in caps and not caps[key]["available"]]
        if blocked:
            labels = "、".join(item["label"] for item in blocked)
            raise CapabilityUnavailable(
                f"可选能力未就绪：{labels}；不启动真实推理",
                details={"requested": requested, "blocked": blocked},
            )

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _engine_env(repo: Path) -> dict[str, str]:
        """官方脚本以 `utils.*` 引用 repo/common 下的模块；随附 venv 的 editable 安装可能失效。"""
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        common = str(repo / "common")
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{common}{os.pathsep}{existing}" if existing else common
        return env

    @staticmethod
    def _terminate(process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return
        try:
            process.terminate()
            process.wait(timeout=5)
            return
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            process.kill()
            process.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass

    @staticmethod
    def _find_psd(out_dir: Path, stem: str) -> Path:
        exact = out_dir / f"{stem}.psd"
        if exact.is_file():
            return exact
        candidates = [path for path in out_dir.glob("*.psd") if not path.stem.endswith("_depth")]
        if not candidates:
            raise EngineRunFailed(
                "官方脚本未产出 PSD",
                details={"out_dir": str(out_dir)},
            )
        return max(candidates, key=lambda path: path.stat().st_mtime)

    def _read_psd(self, psd_path: Path, layer_dir: Path, reporter: ProgressReporter | None = None) -> tuple[list[Layer], Path | None, tuple[int, int]]:
        depth_psd = psd_path.with_name(f"{psd_path.stem}_depth.psd")
        depth_map: dict[str, float] = {}
        if reporter is not None:
            reporter.check()
        if depth_psd.is_file():
            depth_map = self._read_depth_psd(depth_psd, reporter=reporter)
        if reporter is not None:
            reporter.check()
        parts: dict[str, Any] = {}
        info_path = Path(str(psd_path) + ".json")
        if info_path.is_file():
            try:
                payload = json.loads(info_path.read_text(encoding="utf-8"))
                parts = payload.get("parts", {}) if isinstance(payload, dict) else {}
            except (OSError, json.JSONDecodeError):
                parts = {}

        psd = PSDImage.open(str(psd_path))
        if reporter is not None:
            reporter.check()
        layers: list[Layer] = []
        index = 0
        for psd_layer in psd:
            if reporter is not None:
                reporter.check()
            if getattr(psd_layer, "kind", "") != "pixel":
                continue
            raw = psd_layer.numpy()
            if reporter is not None:
                reporter.check()
            if raw is None:
                continue
            rgba = self._to_rgba(raw)
            if reporter is not None:
                reporter.check()
            if rgba is None or int(rgba[..., 3].max()) == 0:
                continue
            bbox = tuple(psd_layer.bbox)
            name = psd_layer.name or f"layer_{index}"
            info = parts.get(name, {}) if isinstance(parts, dict) else {}
            depth = info.get("depth_median")
            if depth is None:
                depth = depth_map.get(name)
            layer = create_layer_from_image(
                Image.fromarray(rgba, "RGBA"),
                name,
                layer_dir,
                order=index,
                visible=bool(psd_layer.visible),
                left=bbox[0],
                top=bbox[1],
                demo=False,
                depth=float(depth) if depth is not None else None,
                semantic=name,
            )
            layer.meta["source"] = "official-see-through-psd"
            layers.append(layer)
            index += 1
            if reporter is not None:
                reporter.check()
        if reporter is not None:
            reporter.check()
        return layers, depth_psd if depth_psd.is_file() else None, (int(psd.width), int(psd.height))

    @staticmethod
    def _to_rgba(arr: np.ndarray) -> np.ndarray | None:
        if arr.ndim == 2:
            arr = np.stack([arr, arr, arr, np.ones_like(arr)], axis=-1)
        if arr.shape[-1] == 1:
            arr = np.repeat(arr, 3, axis=-1)
        if arr.shape[-1] == 3:
            alpha = np.ones(arr.shape[:2], dtype=arr.dtype)
            arr = np.concatenate([arr, alpha[..., None]], axis=-1)
        if arr.shape[-1] != 4:
            return None
        return np.clip(np.round(arr * 255.0), 0, 255).astype(np.uint8)

    @staticmethod
    def _read_depth_psd(path: Path, reporter: ProgressReporter | None = None) -> dict[str, float]:
        out: dict[str, float] = {}
        if reporter is not None:
            reporter.check()
        psd = PSDImage.open(str(path))
        if reporter is not None:
            reporter.check()
        for psd_layer in psd:
            if reporter is not None:
                reporter.check()
            if getattr(psd_layer, "kind", "") != "pixel":
                continue
            arr = psd_layer.numpy()
            if reporter is not None:
                reporter.check()
            if arr is None:
                continue
            if arr.ndim == 3:
                arr = arr[..., 0]
            values = np.round(arr * 255.0).astype(np.uint8)
            nonzero = values[values > 0]
            if nonzero.size:
                out[psd_layer.name] = float(np.median(nonzero)) / 255.0
        if reporter is not None:
            reporter.check()
        return out
