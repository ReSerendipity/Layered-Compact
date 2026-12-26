"""Layer model, alpha compositing, naming rules and depth helpers."""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw, ImageFont

from app.errors import LayerNameConflict, ValidationError


@dataclass
class Layer:
    id: str
    name: str
    order: int
    visible: bool
    path: Path
    left: int
    top: int
    width: int
    height: int
    demo: bool = False
    depth: float | None = None
    semantic: str | None = None
    group: str | None = None
    meta: dict = field(default_factory=dict)

    @property
    def bbox(self) -> tuple[int, int, int, int]:
        return (self.left, self.top, self.left + self.width, self.top + self.height)

    def public(self, url: str | None = None) -> dict:
        data = {
            "id": self.id,
            "name": self.name,
            "order": self.order,
            "visible": self.visible,
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
            "bbox": list(self.bbox),
            "demo": self.demo,
            "depth": self.depth,
            "semantic": self.semantic,
            "group": self.group,
        }
        if url:
            data["url"] = url
        return data


def safe_filename(name: str, fallback: str = "layer") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._-")
    return (cleaned or fallback)[:48]


def normalize_layer_name(raw: str, existing: Iterable[str]) -> str:
    name = " ".join((raw or "").strip().split())
    if not name:
        raise ValidationError("图层名不能为空")
    if len(name) > 64:
        raise ValidationError("图层名最长 64 个字符")
    if any(ord(ch) < 32 for ch in name):
        raise ValidationError("图层名不能包含控制字符")
    if any(token in name for token in ("/", "\\", "\x00")):
        raise ValidationError("图层名不能包含路径分隔符")
    if name in (".", "..") or name.startswith("."):
        raise ValidationError("图层名不能以点开头")
    if name.casefold() in {item.strip().casefold() for item in existing}:
        raise LayerNameConflict(f"图层名已存在: {name}")
    return name


def crop_to_alpha(image: Image.Image) -> tuple[Image.Image, int, int] | None:
    rgba = image.convert("RGBA")
    bbox = rgba.getchannel("A").getbbox()
    if bbox is None:
        return None
    cropped = rgba.crop(bbox)
    if cropped.width == 0 or cropped.height == 0:
        return None
    return cropped, bbox[0], bbox[1]


def create_layer_from_image(
    image: Image.Image,
    name: str,
    layer_dir: Path,
    *,
    order: int = 0,
    visible: bool = True,
    left: int | None = None,
    top: int | None = None,
    demo: bool = False,
    depth: float | None = None,
    semantic: str | None = None,
    group: str | None = None,
) -> Layer:
    layer_dir.mkdir(parents=True, exist_ok=True)
    rgba = image.convert("RGBA")
    if left is None or top is None:
        cropped = crop_to_alpha(rgba)
        if cropped is None:
            raise ValidationError(f"图层 {name} 全透明，无法写入")
        rgba, left, top = cropped
    layer_id = uuid.uuid4().hex[:12]
    filename = f"{order:03d}_{safe_filename(name)}_{layer_id}.png"
    path = layer_dir / filename
    rgba.save(path, "PNG")
    return Layer(
        id=layer_id,
        name=name,
        order=order,
        visible=visible,
        path=path,
        left=int(left),
        top=int(top),
        width=rgba.width,
        height=rgba.height,
        demo=demo,
        depth=depth,
        semantic=semantic or name,
        group=group,
    )


def composite_layers(
    layers: Iterable[Layer],
    size: tuple[int, int],
    *,
    include_hidden: bool = False,
    background: tuple[int, int, int, int] = (0, 0, 0, 0),
) -> Image.Image:
    canvas = Image.new("RGBA", size, background)
    for layer in sorted(layers, key=lambda item: (item.order, item.name)):
        if not layer.visible and not include_hidden:
            continue
        image = Image.open(layer.path).convert("RGBA")
        if image.size != (layer.width, layer.height):
            image = image.resize((layer.width, layer.height), Image.Resampling.LANCZOS)
        canvas.alpha_composite(image, dest=(layer.left, layer.top))
    return canvas


def stamp_demo(image: Image.Image, label: str = "DEMO ONLY") -> Image.Image:
    """Burn a visible DEMO badge into a copy of the composite."""
    stamped = image.convert("RGBA").copy()
    draw = ImageDraw.Draw(stamped)
    width, height = stamped.size
    font_size = max(12, min(width, height) // 28)
    try:
        font = ImageFont.load_default(size=font_size)
    except TypeError:  # older Pillow
        font = ImageFont.load_default()
    text_w = int(draw.textlength(label, font=font))
    pad = max(6, font_size // 3)
    x = max(pad, width - text_w - pad * 3)
    y = max(pad, height - font_size - pad * 3)
    draw.rounded_rectangle(
        [x - pad, y - pad, x + text_w + pad, y + font_size + pad],
        radius=pad,
        fill=(0, 0, 0, 190),
        outline=(255, 196, 0, 255),
        width=2,
    )
    draw.text((x, y), label, fill=(255, 220, 120, 255), font=font)
    return stamped


def reorder_layers(layers: list[Layer], ids: list[str]) -> list[Layer]:
    current = {layer.id: layer for layer in layers}
    if len(ids) != len(layers) or set(ids) != set(current):
        raise ValidationError("重排 ids 必须恰好包含当前全部图层")
    for index, layer_id in enumerate(ids):
        current[layer_id].order = index
    return sorted(layers, key=lambda item: item.order)


def sort_layers_by_depth(layers: list[Layer]) -> list[Layer]:
    """Bottom layer = farthest (largest depth). Depth 0 is nearest, 1 is farthest."""
    ordered = sorted(
        layers,
        key=lambda item: (-(item.depth if item.depth is not None else 0.5), item.name.casefold()),
    )
    for index, layer in enumerate(ordered):
        layer.order = index
    return ordered


def render_depth_preview(layers: Iterable[Layer], size: tuple[int, int]) -> Image.Image | None:
    candidates = [layer for layer in layers if layer.depth is not None]
    if not candidates:
        return None
    canvas = Image.new("L", size, 0)
    for layer in sorted(candidates, key=lambda item: item.order):
        depth = max(0.0, min(1.0, float(layer.depth)))
        # near = bright, far = dark
        value = int(round((1.0 - depth) * 255))
        image = Image.open(layer.path).convert("RGBA")
        mask = image.getchannel("A")
        fill = Image.new("L", image.size, value)
        canvas.paste(fill, (layer.left, layer.top), mask)
    return canvas.convert("RGB")
