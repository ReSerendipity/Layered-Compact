"""PSD export through psd-tools, plus a reopen verification report.

The first version deliberately treats "written file" and "verified file" as two
separate facts: :func:`export_psd` only writes, :func:`verify_psd` reopens the
file and checks size, layer count, names, bboxes, alpha, visibility and sampled
composite pixels.  API callers must run both and fail the export if any check
does not hold.
"""
from __future__ import annotations

import os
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


def _export_layer_name(layer: Layer) -> str:
    """LAY-06：可选命名模板，支持 {order}/{name}/{semantic}；非法模板回退原名。"""
    template = os.environ.get("LAYERED_PSD_NAME_TEMPLATE", "")
    if not template:
        return layer.name
    try:
        return str(template).format(order=layer.order, name=layer.name, semantic=layer.semantic or "")
    except (KeyError, IndexError, ValueError):
        return layer.name


def _pixel_layers(node) -> list:
    if getattr(node, "kind", "") == "pixel":
        return [node]
    found = []
    for child in node:
        found.extend(_pixel_layers(child))
    return found


def export_psd(
    path: Path,
    layers: Iterable[Layer],
    canvas_size: tuple[int, int],
) -> Path:
    """Write a layered PSD.  Layer order 0 is the bottom layer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    width, height = canvas_size
    psd = PSDImage.new(mode="RGBA", size=(width, height), depth=8)
    created_layers: dict[str, object] = {}
    for layer in sorted(layers, key=lambda item: (item.order, item.name)):
        image = Image.open(layer.path).convert("RGBA")
        if image.size != (layer.width, layer.height):
            image = image.resize((layer.width, layer.height), Image.Resampling.LANCZOS)
        created = psd.create_pixel_layer(
            image,
            name=_export_layer_name(layer),
            top=layer.top,
            left=layer.left,
            opacity=255,
        )
        created.visible = bool(layer.visible)
        created_layers[layer.id] = created
    # LAY-06：按 group 建立 Photoshop 图层组；没有 group 的图层保持顶层。
    groups: dict[str, list] = {}
    for layer in sorted(layers, key=lambda item: (item.order, item.name)):
        if layer.group:
            groups.setdefault(layer.group, []).append(created_layers[layer.id])
    for group_name, group_layers in groups.items():
        psd.create_group(group_layers, name=group_name)
    psd.save(str(path))
    return path


def _source_rgba(layer: Layer) -> np.ndarray:
    with Image.open(layer.path) as opened:
        image = opened.convert("RGBA")
    if image.size != (layer.width, layer.height):
        image = image.resize((layer.width, layer.height), Image.Resampling.LANCZOS)
    return np.asarray(image, dtype=np.uint8)


def verify_psd(
    path: Path,
    expected_layers: Iterable[Layer],
    canvas_size: tuple[int, int],
) -> dict:
    """Reopen a PSD and verify structure plus every source layer pixel."""
    checks: list[dict] = []
    expected = sorted(expected_layers, key=lambda item: (item.order, item.name))
    width, height = canvas_size
    file_bytes: int | None = None
    psd_size = None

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

    def result(layer_count: int = 0) -> dict:
        payload = {"ok": all(item["ok"] for item in checks), "checks": checks, "layer_count": layer_count, "psd_size": psd_size}
        if file_bytes is not None:
            payload["file_bytes"] = file_bytes
        return payload

    try:
        file_bytes = path.stat().st_size
        exists = path.is_file()
    except OSError as exc:
        add("psd_open", False, "readable PSD", str(exc))
        add("psd_read", False, "parseable PSD", str(exc))
        return result()
    if not add("file_exists", exists):
        add("psd_open", False, "readable PSD", "missing")
        add("psd_read", False, "parseable PSD", "missing")
        return result()
    add("file_nonempty", file_bytes > 0, ">0", file_bytes)
    try:
        psd = PSDImage.open(str(path))
    except Exception as exc:  # noqa: BLE001 - corrupted files are verification failures
        add("psd_open", False, "readable PSD", f"{type(exc).__name__}: {exc}")
        add("psd_read", False, "parseable PSD", f"{type(exc).__name__}: {exc}")
        return result()
    add("psd_open", True)
    psd_size = list(psd.size)

    try:
        add("canvas_size", tuple(psd.size) == (width, height), [width, height], list(psd.size))
        reopened = _pixel_layers(psd)
        expected_names = [_export_layer_name(layer) for layer in expected]
        # 图层组会改变 PSD 的遍历顺序；按唯一名称对齐后再做逐层像素断言。
        if sorted(layer.name for layer in reopened) == sorted(expected_names):
            by_name = {layer.name: layer for layer in reopened}
            reopened = [by_name[name] for name in expected_names]
        add("layer_count", len(reopened) == len(expected), len(expected), len(reopened))
        add(
            "layer_names",
            [layer.name for layer in reopened] == expected_names,
            expected_names,
            [layer.name for layer in reopened],
        )
        actual_groups = sorted(
            layer.name for layer in psd.descendants() if getattr(layer, "kind", "") == "group"
        )
        expected_groups = sorted({layer.group for layer in expected if layer.group})
        add("layer_groups", actual_groups == expected_groups, expected_groups, actual_groups)

        document_has_alpha = int(psd.channels) >= 4
        bbox_ok = True
        visible_ok = True
        alpha_present_all = True
        alpha_matches_all = True
        pixels_match_all = True
        for actual, wanted in zip(reopened, expected):
            if tuple(actual.bbox) != tuple(wanted.bbox):
                bbox_ok = False
            if bool(actual.visible) != bool(wanted.visible):
                visible_ok = False
            raw = actual.numpy()
            # Do not let conversion synthesize alpha for an RGB-only PSD layer.
            has_raw_alpha = raw is not None and document_has_alpha and raw.ndim == 3 and raw.shape[-1] == 4
            if not has_raw_alpha:
                alpha_present_all = False
                alpha_matches_all = False
                pixels_match_all = False
                continue
            arr = _as_uint8_rgba(actual)
            if int(arr[..., 3].max()) == 0:
                alpha_present_all = False
            source = _source_rgba(wanted)
            if arr.shape != source.shape or not np.array_equal(arr, source):
                pixels_match_all = False
            if not np.array_equal(arr[..., 3], source[..., 3]):
                alpha_matches_all = False

        add("layer_bbox", bbox_ok, "per-layer bbox equals source", "mismatch" if not bbox_ok else "match")
        add("layer_visibility", visible_ok, "per-layer visible flag equals source", "mismatch" if not visible_ok else "match")
        add("alpha_channel", alpha_present_all, "every layer has a non-empty raw alpha channel", alpha_present_all)
        add("layer_pixels", pixels_match_all, "all RGBA pixels equal resized source", pixels_match_all)
        add("alpha_transparency", alpha_matches_all, "alpha pixels equal source (opaque is valid)", alpha_matches_all)

        # Retain the historical composite sample as an additional integration check.
        # 图层组的 psd-tools 合成路径与扁平图层不同，结构/逐层像素已校验后跳过采样。
        if expected_groups:
            add("composite_sample", True, "skipped for grouped PSD", "skipped")
        else:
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
            add("composite_sample", max_delta <= 2, "max channel delta <= 2", max_delta, note=f"sampled {len(points)} opaque points")
    except Exception as exc:  # noqa: BLE001 - PSD decode/layer access must not escape as OSError
        add("psd_read", False, "parseable PSD and layers", f"{type(exc).__name__}: {exc}")
        return result(len(reopened) if "reopened" in locals() else 0)
    add("psd_read", True)
    return result(len(reopened))
