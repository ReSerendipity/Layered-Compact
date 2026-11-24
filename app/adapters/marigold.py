"""Marigold depth adapter.

The first version does not run Marigold standalone.  It exposes preflight state
and reads the official ``*_depth.psd`` produced by See-Through so the layer
stack can be sorted by median depth.  Without weights it stays NOT_READY; no
synthetic depth is passed off as Marigold output.
"""
from __future__ import annotations

from pathlib import Path

from psd_tools import PSDImage

from app.errors import ModelNotReady
from app.models_registry import ModelRegistry
from app.pipeline.layers import Layer


class MarigoldAdapter:
    def __init__(self, registry: ModelRegistry):
        self.registry = registry

    def preflight(self) -> dict:
        return self.registry.preflight("marigold")

    def load(self) -> dict:
        return self.registry.load("marigold")

    def unload(self) -> dict:
        return {"released": True, "mode": "read-only", "state": self.registry.state("marigold")}

    def read_depth_psd(self, path: Path) -> dict[str, float]:
        if not path.is_file():
            raise ModelNotReady(
                "缺少 Marigold 深度 PSD",
                details={"path": str(path), "hint": "真实 See-Through 任务会生成 <stem>_depth.psd"},
            )
        result: dict[str, float] = {}
        psd = PSDImage.open(str(path))
        for layer in psd:
            if getattr(layer, "kind", "") != "pixel":
                continue
            arr = layer.numpy()
            if arr.ndim == 3:
                arr = arr[..., 0]
            values = (arr * 255.0).round().astype("uint8")
            nonzero = values[values > 0]
            if nonzero.size:
                result[layer.name] = float(nonzero.astype("float32").mean() / 255.0)
        return result

    @staticmethod
    def attach_depth(layers: list[Layer], depth_map: dict[str, float]) -> list[Layer]:
        for layer in layers:
            if layer.depth is None and layer.name in depth_map:
                layer.depth = depth_map[layer.name]
        return layers
