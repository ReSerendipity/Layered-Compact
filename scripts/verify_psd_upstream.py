"""Reopen an upstream See-Through PSD and report its structure.

Checks canvas size, pixel-layer count, layer names, bboxes, visibility,
alpha channels and the depth ordering recorded in the sidecar JSON.
Prints a JSON report and writes an optional composite preview PNG.
"""

import argparse
import json
import os
import sys

import numpy as np
from PIL import Image
from psd_tools import PSDImage


def rgba_u8(layer):
    arr = layer.numpy()
    if arr.ndim == 2:
        arr = np.stack([arr, arr, arr, np.ones_like(arr)], axis=-1)
    if arr.shape[-1] == 3:
        arr = np.concatenate([arr, np.ones(arr.shape[:2] + (1,))], axis=-1)
    return np.clip(np.round(arr * 255.0), 0, 255).astype(np.uint8)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--psd", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--preview", default="")
    a = ap.parse_args()

    psd_path = os.path.abspath(a.psd)
    js_path = psd_path + ".json"
    with open(js_path, encoding="utf-8") as f:
        info = json.load(f)
    parts = info.get("parts", {})
    frame = info.get("frame_size")

    psd = PSDImage.open(psd_path)
    layers = [psd_layer for psd_layer in psd if getattr(psd_layer, "kind", "") == "pixel"]

    rows = []
    alpha_ok = True
    transparency = False
    bbox_mismatch = []
    unknown = []
    for layer in layers:
        arr = rgba_u8(layer)
        alpha = arr[..., 3]
        info_part = parts.get(layer.name)
        if info_part is None:
            unknown.append(layer.name)
        elif [int(v) for v in info_part["xyxy"]] != [int(v) for v in layer.bbox]:
            bbox_mismatch.append({"name": layer.name, "json": info_part["xyxy"], "psd": list(layer.bbox)})
        if int(alpha.max()) == 0:
            alpha_ok = False
        if int(alpha.min()) == 0:
            transparency = True
        rows.append({
            "name": layer.name,
            "bbox": [int(v) for v in layer.bbox],
            "visible": bool(layer.visible),
            "opacity": int(layer.opacity),
            "alpha_min": int(alpha.min()),
            "alpha_max": int(alpha.max()),
            "opaque_ratio": round(float((alpha > 10).mean()), 4),
            "depth_median": info_part.get("depth_median") if info_part else None,
        })

    names_psd = [r["name"] for r in rows]
    missing_in_psd = [k for k in parts if k not in names_psd]

    # layer order must be bottom->top as depth_median descending
    depth_seq = [r["depth_median"] for r in rows if r["depth_median"] is not None]
    ordered = all(depth_seq[i] >= depth_seq[i + 1] for i in range(len(depth_seq) - 1))

    checks = {
        "psd_exists": os.path.isfile(psd_path),
        "canvas_size": list(psd.size) == ([frame[1], frame[0]] if frame else [psd.size[0], psd.size[1]]),
        "layer_count_equals_json": len(rows) == len(parts),
        "layer_names_match_json": not unknown and not missing_in_psd,
        "layer_bbox_match_json": not bbox_mismatch,
        "all_layers_visible": all(r["visible"] for r in rows),
        "alpha_channel_non_empty": alpha_ok,
        "alpha_has_transparency": transparency,
        "depth_order_descending": ordered,
    }

    depth_psd_path = os.path.splitext(psd_path)[0] + "_depth.psd"
    depth_layers = 0
    if os.path.isfile(depth_psd_path):
        depth_layers = len([psd_layer for psd_layer in PSDImage.open(depth_psd_path) if getattr(psd_layer, "kind", "") == "pixel"])

    report = {
        "psd": psd_path,
        "psd_bytes": os.path.getsize(psd_path),
        "canvas": list(psd.size),
        "layer_count": len(rows),
        "json_parts": len(parts),
        "depth_psd": depth_psd_path if depth_layers else None,
        "depth_psd_layer_count": depth_layers,
        "checks": checks,
        "ok": all(checks.values()) and depth_layers == len(rows),
        "missing_in_psd": missing_in_psd,
        "unknown_in_json": unknown,
        "bbox_mismatch": bbox_mismatch,
        "layers": rows,
    }

    if a.preview:
        # Flatten visible pixel layers over white in PSD order (bottom -> top).
        canvas = Image.new("RGBA", psd.size, (255, 255, 255, 255))
        for layer in layers:
            if not layer.visible:
                continue
            canvas.alpha_composite(Image.fromarray(rgba_u8(layer)), dest=(int(layer.left), int(layer.top)))
        canvas.convert("RGB").save(a.preview)

    text = json.dumps(report, indent=2, ensure_ascii=False)
    if a.out:
        with open(os.path.abspath(a.out), "w", encoding="utf-8") as f:
            f.write(text + "\n")
    print(text)
    sys.exit(0 if report["ok"] else 3)


if __name__ == "__main__":
    main()
