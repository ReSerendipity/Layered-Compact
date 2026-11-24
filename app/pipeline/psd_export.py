"""PSD export through psd-tools, plus a reopen verification report.

The first version deliberately treats "written file" and "verified file" as two
separate facts: :func:`export_psd` only writes, :func:`verify_psd` reopens the
file and checks size, layer count, names, bboxes, alpha, visibility and sampled
composite pixels.  API callers must run both and fail the export if any check
does not hold.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

import numpy as np
from PIL import Image
from psd_tools import PSDImage

from app.pipeline.layers import Layer, composite_layers


def _as_uint8_rgba(layer) -> np.ndarray:
    arr = layer.numpy()
    if arr.ndim == 2:
        arr = np.stack([arr, arr, arr, np.ones_like(arr)], axis=-1)
    if arr.shape[-1] == 3:
        alpha = np.ones(arr.shape[:2], dtype=arr.dtype)
        arr = np.concatenate([arr, alpha[..., None]], axis=-1)
    return np.clip(np.round(arr * 255.0), 0, 255).astype(np.uint8)


def export_psd(
    path: Path,
    layers: Iterable[Layer],
    canvas_size: tuple[int, int],
) -> Path:
    """Write a layered PSD.  Layer order 0 is the bottom layer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    width, height = canvas_size
    psd = PSDImage.new(mode="RGBA", size=(width, height), depth=8)
    for layer in sorted(layers, key=lambda item: (item.order, item.name)):
        image = Image.open(layer.path).convert("RGBA")
        if image.size != (layer.width, layer.height):
            image = image.resize((layer.width, layer.height), Image.Resampling.LANCZOS)
        created = psd.create_pixel_layer(
            image,
            name=layer.name,
            top=layer.top,
            left=layer.left,
            opacity=255,
        )
        created.visible = bool(layer.visible)
    psd.save(str(path))
    return path


def verify_psd(
    path: Path,
    expected_layers: Iterable[Layer],
    canvas_size: tuple[int, int],
) -> dict:
    """Reopen a PSD and assert the structure that a user would rely on."""
    checks: list[dict] = []
    expected = sorted(expected_layers, key=lambda item: (item.order, item.name))
    width, height = canvas_size

    def add(name: str, ok: bool, expected_value=None, actual_value=None, note: str | None = None):
        item = {"name": name, "ok": bool(ok)}
        if expected_value is not None:
            item["expected"] = expected_value
        if actual_value is not None:
            item["actual"] = actual_value
        if note:
            item["note"] = note
        checks.append(item)
        return ok

    if not add("file_exists", path.is_file()):
        return {"ok": False, "checks": checks, "layer_count": 0, "psd_size": None}
    add("file_nonempty", path.stat().st_size > 0, ">0", path.stat().st_size)

    psd = PSDImage.open(str(path))
    add("canvas_size", tuple(psd.size) == (width, height), [width, height], list(psd.size))

    reopened = [layer for layer in psd if getattr(layer, "kind", "") == "pixel"]
    add("layer_count", len(reopened) == len(expected), len(expected), len(reopened))
    add(
        "layer_names",
        [layer.name for layer in reopened] == [layer.name for layer in expected],
        [layer.name for layer in expected],
        [layer.name for layer in reopened],
    )

    bbox_ok = True
    visible_ok = True
    alpha_present_all = True
    has_transparency = False
    for actual, wanted in zip(reopened, expected):
        if tuple(actual.bbox) != tuple(wanted.bbox):
            bbox_ok = False
        if bool(actual.visible) != bool(wanted.visible):
            visible_ok = False
        arr = _as_uint8_rgba(actual)
        if arr.shape[-1] != 4:
            alpha_present_all = False
            continue
        alpha = arr[..., 3]
        if int(alpha.max()) == 0:
            alpha_present_all = False
        if int(alpha.min()) == 0:
            has_transparency = True

    add("layer_bbox", bbox_ok, "per-layer bbox equals source", "mismatch" if not bbox_ok else "match")
    add("layer_visibility", visible_ok, "per-layer visible flag equals source", "mismatch" if not visible_ok else "match")
    add("alpha_channel", alpha_present_all, "every layer has a non-empty alpha channel", alpha_present_all)
    add("alpha_transparency", has_transparency, "at least one layer has alpha=0 pixels", has_transparency)

    # Composite sample check: only sample points that are opaque in memory.
    memory = composite_layers(expected, (width, height), include_hidden=False).convert("RGB")
    memory_arr = np.array(memory)
    psd_composite = psd.composite().convert("RGB")
    psd_arr = np.array(psd_composite)
    points: list[tuple[int, int]] = []
    for layer in expected:
        if not layer.visible:
            continue
        cx = min(max(layer.left + layer.width // 2, 0), width - 1)
        cy = min(max(layer.top + layer.height // 2, 0), height - 1)
        if memory_arr[cy, cx].any():
            points.append((cx, cy))
    for point in ((0, 0), (width - 1, height - 1)):
        if memory_arr[point[1], point[0]].any():
            points.append(point)
    if not points:
        points = [(width // 2, height // 2)]
    max_delta = 0
    for x, y in points:
        delta = int(np.abs(memory_arr[y, x].astype(int) - psd_arr[y, x].astype(int)).max())
        max_delta = max(max_delta, delta)
    add(
        "composite_sample",
        max_delta <= 2,
        "max channel delta <= 2",
        max_delta,
        note=f"sampled {len(points)} opaque points",
    )

    ok = all(item["ok"] for item in checks)
    return {
        "ok": ok,
        "checks": checks,
        "layer_count": len(reopened),
        "psd_size": list(psd.size),
        "file_bytes": path.stat().st_size,
    }
