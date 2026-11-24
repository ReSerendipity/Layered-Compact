"""Procedural DEMO character.

This is intentionally *not* derived from the uploaded image.  It exists so the
layer list, compositing, PSD export and reopen verification can be exercised
without model weights.  Every layer name carries the DEMO prefix and every
layer object has ``demo=True``; the UI and exports stamp the result as DEMO.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from app.pipeline.layers import Layer, create_layer_from_image

PREFIX = "DEMO_"
NOTICE = "DEMO 合成示例，不代表真实拆层；真实 See-Through 模型未运行。"


def _canvas(size: tuple[int, int], scale: int = 2) -> Image.Image:
    width, height = size
    return Image.new("RGBA", (width * scale, height * scale), (0, 0, 0, 0))


def _down(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    return image.resize(size, Image.Resampling.LANCZOS)


def build_demo_layers(
    size: tuple[int, int],
    layer_dir: Path,
    *,
    prefix: str = PREFIX,
    notice: str = NOTICE,
) -> tuple[list[Layer], str]:
    width, height = size
    scale = 2
    W, H = width * scale, height * scale
    cx = W / 2

    layers: list[tuple[str, Image.Image, float]] = []

    # 1) back hair
    img = _canvas(size)
    d = ImageDraw.Draw(img)
    d.ellipse([cx - 0.23 * W, 0.09 * H, cx + 0.23 * W, 0.64 * H], fill=(38, 92, 96, 255))
    d.polygon(
        [(cx - 0.23 * W, 0.30 * H), (cx - 0.30 * W, 0.60 * H), (cx - 0.19 * W, 0.62 * H), (cx - 0.16 * W, 0.32 * H)],
        fill=(30, 76, 80, 255),
    )
    d.polygon(
        [(cx + 0.23 * W, 0.30 * H), (cx + 0.30 * W, 0.60 * H), (cx + 0.19 * W, 0.62 * H), (cx + 0.16 * W, 0.32 * H)],
        fill=(30, 76, 80, 255),
    )
    layers.append((prefix + "back_hair", _down(img, size), 0.95))

    # 2) clothing / body
    img = _canvas(size)
    d = ImageDraw.Draw(img)
    d.polygon(
        [(cx - 0.17 * W, 0.43 * H), (cx + 0.17 * W, 0.43 * H), (cx + 0.13 * W, 0.65 * H), (cx - 0.13 * W, 0.65 * H)],
        fill=(238, 240, 245, 255),
    )
    d.polygon(
        [(cx - 0.21 * W, 0.64 * H), (cx + 0.21 * W, 0.64 * H), (cx + 0.26 * W, 0.80 * H), (cx - 0.26 * W, 0.80 * H)],
        fill=(52, 74, 120, 255),
    )
    for side in (-1, 1):
        d.polygon(
            [
                (cx + side * 0.16 * W, 0.45 * H),
                (cx + side * 0.24 * W, 0.50 * H),
                (cx + side * 0.20 * W, 0.64 * H),
                (cx + side * 0.13 * W, 0.58 * H),
            ],
            fill=(238, 240, 245, 255),
        )
    d.rectangle([cx - 0.045 * W, 0.43 * H, cx + 0.045 * W, 0.52 * H], fill=(176, 44, 62, 255))
    layers.append((prefix + "clothing", _down(img, size), 0.80))

    # 3) limbs (legs + hands)
    img = _canvas(size)
    d = ImageDraw.Draw(img)
    for side in (-1, 1):
        leg_x = cx + side * 0.075 * W
        d.rounded_rectangle(
            [leg_x - 0.045 * W, 0.78 * H, leg_x + 0.045 * W, 0.94 * H],
            radius=0.03 * W,
            fill=(247, 216, 196, 255),
        )
        d.ellipse([leg_x - 0.055 * W, 0.93 * H, leg_x + 0.055 * W, 0.97 * H], fill=(70, 52, 48, 255))
        d.ellipse(
            [cx + side * 0.22 * W - 0.025 * W, 0.60 * H - 0.02 * H, cx + side * 0.22 * W + 0.025 * W, 0.60 * H + 0.02 * H],
            fill=(247, 216, 196, 255),
        )
    layers.append((prefix + "limbs", _down(img, size), 0.72))

    # 4) face + neck + ears
    img = _canvas(size)
    d = ImageDraw.Draw(img)
    d.rectangle([cx - 0.05 * W, 0.36 * H, cx + 0.05 * W, 0.46 * H], fill=(247, 216, 196, 255))
    d.ellipse([cx - 0.16 * W, 0.16 * H, cx + 0.16 * W, 0.44 * H], fill=(250, 226, 208, 255))
    for side in (-1, 1):
        d.ellipse(
            [cx + side * 0.17 * W - 0.025 * W, 0.27 * H - 0.04 * H, cx + side * 0.17 * W + 0.025 * W, 0.27 * H + 0.04 * H],
            fill=(247, 210, 192, 255),
        )
    layers.append((prefix + "face", _down(img, size), 0.62))

    # 5) eyes / brows / mouth
    img = _canvas(size)
    d = ImageDraw.Draw(img)
    for side in (-1, 1):
        eye_cx = cx + side * 0.065 * W
        eye_cy = 0.285 * H
        d.ellipse([eye_cx - 0.045 * W, eye_cy - 0.026 * H, eye_cx + 0.045 * W, eye_cy + 0.026 * H], fill=(252, 252, 252, 255))
        d.ellipse([eye_cx - 0.027 * W, eye_cy - 0.021 * H, eye_cx + 0.027 * W, eye_cy + 0.021 * H], fill=(64, 138, 150, 255))
        d.ellipse([eye_cx - 0.013 * W, eye_cy - 0.013 * H, eye_cx + 0.013 * W, eye_cy + 0.013 * H], fill=(24, 32, 38, 255))
        d.ellipse([eye_cx - 0.006 * W, eye_cy - 0.008 * H, eye_cx + 0.002 * W, eye_cy - 0.001 * H], fill=(255, 255, 255, 255))
        d.arc(
            [eye_cx - 0.048 * W, eye_cy - 0.034 * H, eye_cx + 0.048 * W, eye_cy + 0.008 * H],
            start=200,
            end=340,
            fill=(40, 50, 56, 255),
            width=max(1, int(0.003 * W)),
        )
        d.line(
            [(eye_cx - 0.040 * W, 0.252 * H), (eye_cx + 0.040 * W, 0.248 * H)],
            fill=(70, 62, 60, 255),
            width=max(1, int(0.004 * W)),
        )
    d.arc(
        [cx - 0.028 * W, 0.335 * H, cx + 0.028 * W, 0.365 * H],
        start=20,
        end=160,
        fill=(190, 90, 92, 255),
        width=max(1, int(0.004 * W)),
    )
    layers.append((prefix + "eyes", _down(img, size), 0.50))

    # 6) front hair / bangs
    img = _canvas(size)
    d = ImageDraw.Draw(img)
    d.pieslice([cx - 0.18 * W, 0.08 * H, cx + 0.18 * W, 0.30 * H], start=180, end=360, fill=(46, 112, 116, 255))
    for offset in (-0.11, -0.03, 0.05, 0.12):
        d.polygon(
            [
                (cx + offset * W, 0.15 * H),
                (cx + (offset + 0.045) * W, 0.15 * H),
                (cx + (offset + 0.025) * W, 0.255 * H),
                (cx + (offset - 0.010) * W, 0.235 * H),
            ],
            fill=(52, 124, 128, 255),
        )
    d.arc(
        [cx - 0.17 * W, 0.10 * H, cx + 0.17 * W, 0.28 * H],
        start=200,
        end=340,
        fill=(30, 84, 88, 255),
        width=max(1, int(0.004 * W)),
    )
    layers.append((prefix + "front_hair", _down(img, size), 0.40))

    # 7) ribbon accessory
    img = _canvas(size)
    d = ImageDraw.Draw(img)
    ribbon_cx = cx + 0.13 * W
    ribbon_cy = 0.14 * H
    d.polygon(
        [(ribbon_cx, ribbon_cy), (ribbon_cx + 0.075 * W, ribbon_cy - 0.035 * H), (ribbon_cx + 0.075 * W, ribbon_cy + 0.035 * H)],
        fill=(206, 64, 96, 255),
    )
    d.polygon(
        [(ribbon_cx, ribbon_cy), (ribbon_cx - 0.075 * W, ribbon_cy - 0.035 * H), (ribbon_cx - 0.075 * W, ribbon_cy + 0.035 * H)],
        fill=(206, 64, 96, 255),
    )
    d.ellipse([ribbon_cx - 0.018 * W, ribbon_cy - 0.022 * H, ribbon_cx + 0.018 * W, ribbon_cy + 0.022 * H], fill=(168, 42, 72, 255))
    layers.append((prefix + "ribbon", _down(img, size), 0.34))

    built: list[Layer] = []
    for index, (name, image, depth) in enumerate(layers):
        built.append(
            create_layer_from_image(
                image,
                name,
                layer_dir,
                order=index,
                demo=True,
                depth=depth,
                semantic=name,
            )
        )
    return built, notice
