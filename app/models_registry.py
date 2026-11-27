"""Model manifest and preflight state machine.

States:
    NOT_READY  - official repo, script or weights are missing
    READY      - preflight passed; the actual pipeline loads in a subprocess at job time
    LOADED     - reserved for in-process adapters (not used by the subprocess engine)
    ERROR      - load attempt failed (kept for UI honesty)
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from app.capabilities import probe_optional_capabilities
from app.config import ROOT, configured_path, env_path, models_config
from app.errors import ModelNotReady, NotFound


class ModelRegistry:
    def __init__(self, config: dict[str, Any] | None = None):
        self.config = config or models_config()
        self.models: dict[str, Any] = self.config.get("models", {})
        self._states: dict[str, str] = {}
        self._reasons: dict[str, str] = {}
        self.refresh()

    # ------------------------------------------------------------------ paths
    def weight_path(self, model_id: str, weight_key: str) -> Path:
        model = self._require_model(model_id)
        spec = model["weights"][weight_key]
        return configured_path(spec, spec["default_dir"])

    def repo_dir(self) -> Path:
        engine = self.models["seethrough"]["engine"]
        explicit = env_path(engine.get("repo_dir_env"))
        if explicit is not None:
            return explicit
        return (ROOT / engine["default_repo_dir"]).resolve()

    def python_executable(self) -> str:
        engine = self.models["seethrough"]["engine"]
        return os.environ.get(engine.get("python_env", ""), "") or engine.get("default_python", "python")

    def _require_model(self, model_id: str) -> dict[str, Any]:
        if model_id not in self.models:
            raise NotFound(f"未知模型: {model_id}")
        return self.models[model_id]

    # --------------------------------------------------------------- preflight
    def preflight(self, model_id: str) -> dict[str, Any]:
        if model_id == "demo":
            return {"ready": True, "missing": [], "notes": ["DEMO 引擎无需权重"]}
        if model_id == "qwen_image_layered":
            return {
                "ready": False,
                "missing": [
                    {
                        "item": "scope",
                        "hint": "Qwen-Image-Layered 为 20B 对比项，不属于 6–16GB 首版运行路径；仅记录，不接入。",
                    }
                ],
                "notes": [],
            }
        if model_id == "seethrough":
            return self._preflight_seethrough()
        if model_id == "marigold":
            return self._preflight_marigold()
        raise NotFound(f"未知模型: {model_id}")

    def _preflight_seethrough(self) -> dict[str, Any]:
        missing: list[dict] = []
        repo = self.repo_dir()
        engine = self.models["seethrough"]["engine"]
        scripts = engine["scripts"]
        script_path = repo / scripts["bf16"]
        if not repo.is_dir():
            missing.append(
                {
                    "item": "official_repo",
                    "path": str(repo),
                    "hint": "git clone https://github.com/shitagaki-lab/see-through 到该目录，或设置 LAYERED_SEETHROUGH_HOME",
                }
            )
        elif not script_path.is_file():
            missing.append({"item": "inference_script", "path": str(script_path), "hint": "官方仓库不完整，缺少 inference/scripts/inference_psd.py"})
        weights = {}
        for key in ("layerdiff", "marigold"):
            path = self.weight_path("seethrough", key)
            ok = (path / "model_index.json").is_file()
            weights[key] = {"path": str(path), "present": ok}
            if not ok:
                missing.append(
                    {
                        "item": f"weights.{key}",
                        "path": str(path),
                        "hint": f"下载 {self.models['seethrough']['weights'][key]['repo']} 到该目录（不随仓库分发）",
                    }
                )
        return {
            "ready": not missing,
            "missing": missing,
            "repo_dir": str(repo),
            "python": self.python_executable(),
            "weights": weights,
            "optional": probe_optional_capabilities(self),
            "notes": [],
        }

    def _preflight_marigold(self) -> dict[str, Any]:
        path = self.weight_path("marigold", "marigold")
        ok = (path / "model_index.json").is_file()
        missing = []
        if not ok:
            missing.append(
                {
                    "item": "weights.marigold",
                    "path": str(path),
                    "hint": "下载 24yearsold/seethroughv0.0.1_marigold 到该目录",
                }
            )
        return {"ready": ok, "missing": missing, "weights": {"marigold": {"path": str(path), "present": ok}}, "notes": []}

    def refresh(self) -> None:
        for model_id in self.models:
            result = self.preflight(model_id)
            self._states[model_id] = "READY" if result.get("ready") else "NOT_READY"
            if result.get("ready"):
                blocked = [item["key"] for item in result.get("optional", []) if not item.get("available")]
                reason = "预检通过；首次真实任务在子进程加载模型"
                if blocked:
                    reason += f"；可选能力缺失 {len(blocked)} 项（{', '.join(blocked)}），不影响核心 READY"
                self._reasons[model_id] = reason
            else:
                reasons = [item.get("hint", item.get("item", "")) for item in result.get("missing", [])]
                self._reasons[model_id] = "；".join(reasons) or "未就绪"
        self._states["demo"] = "READY"
        self._reasons["demo"] = "程序化 DEMO 合成，无需权重；不代表真实拆层"

    def load(self, model_id: str) -> dict[str, Any]:
        if model_id == "demo":
            return {"model_id": model_id, "state": "READY", "message": "DEMO 引擎无需加载"}
        result = self.preflight(model_id)
        if not result.get("ready"):
            self._states[model_id] = "NOT_READY"
            self._reasons[model_id] = "；".join(item.get("hint", "") for item in result.get("missing", []))
            raise ModelNotReady(
                f"{model_id} 未就绪，不能假加载",
                details={"model_id": model_id, "missing": result.get("missing", [])},
            )
        self._states[model_id] = "READY"
        self._reasons[model_id] = "预检通过；首次真实任务在子进程加载模型"
        return {
            "model_id": model_id,
            "state": "READY",
            "message": "预检通过；首次真实任务在子进程加载模型",
        }

    def state(self, model_id: str) -> str:
        if model_id not in self._states:
            raise NotFound(f"未知模型: {model_id}")
        return self._states[model_id]

    def unload_all(self) -> dict[str, str]:
        self.refresh()
        return dict(self._states)

    # ------------------------------------------------------------------ view
    def models_payload(self) -> dict[str, Any]:
        items = []
        for model_id, model in self.models.items():
            preflight = self.preflight(model_id)
            weights = []
            total = 0.0
            for key, spec in model.get("weights", {}).items():
                path = configured_path(spec, spec["default_dir"])
                present = (path / spec["required_marker"]).is_file() if spec.get("required_marker") else path.exists()
                total += float(spec.get("size_gb") or 0)
                weights.append(
                    {
                        "key": key,
                        "repo": spec.get("repo"),
                        "url": spec.get("url"),
                        "license": spec.get("license"),
                        "size_gb": spec.get("size_gb"),
                        "optional": bool(spec.get("optional")),
                        "path": str(path),
                        "present": bool(present),
                        "download_hint": f"huggingface-cli download {spec.get('repo')} --local-dir \"{path}\"",
                    }
                )
            items.append(
                {
                    "id": model_id,
                    "display_name": model.get("display_name"),
                    "role": model.get("role"),
                    "code_url": model.get("code_url"),
                    "paper_url": model.get("paper_url"),
                    "code_license": model.get("code_license"),
                    "access_date": model.get("access_date"),
                    "state": self._states.get(model_id, "NOT_READY"),
                    "state_reason": self._reasons.get(model_id, ""),
                    "missing": preflight.get("missing", []),
                    "repo_dir": preflight.get("repo_dir", ""),
                    "python": preflight.get("python", ""),
                    "optional_capabilities": preflight.get("optional", []),
                    "weights": weights,
                    "total_size_gb": round(total, 1),
                    "notes": model.get("notes", []),
                }
            )
        demo = self.config.get("demo", {})
        return {
            "models": items,
            "demo": {
                "id": "demo",
                "display_name": demo.get("display_name", "DEMO composite engine"),
                "role": demo.get("role", "demo_only"),
                "notice": demo.get("notice"),
                "state": self._states.get("demo", "READY"),
                "state_reason": self._reasons.get("demo", ""),
            },
            "engine": {
                "repo_dir": str(self.repo_dir()),
                "python": self.python_executable(),
                "repo_dir_env": self.models["seethrough"]["engine"].get("repo_dir_env"),
                "python_env": self.models["seethrough"]["engine"].get("python_env"),
            },
        }

    def seethrough_scripts(self) -> dict[str, str]:
        return dict(self.models["seethrough"]["engine"]["scripts"])

    def config_for(self, model_id: str) -> dict[str, Any]:
        return self._require_model(model_id)
