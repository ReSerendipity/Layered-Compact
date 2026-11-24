from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from app.errors import LayerNameConflict, ValidationError
from app.pipeline.layers import (
    composite_layers,
    create_layer_from_image,
    normalize_layer_name,
    render_depth_preview,
    sort_layers_by_depth,
    stamp_demo,
)


def solid(size, rgba):
    return Image.new("RGBA", size, rgba)


def test_composite_respects_order_and_alpha(tmp_path):
    size = (120, 80)
    bottom = create_layer_from_image(solid(size, (255, 0, 0, 255)), "bottom", tmp_path, order=0)
    top = create_layer_from_image(solid(size, (0, 255, 0, 128)), "top", tmp_path, order=1)
    result = composite_layers([top, bottom], size)
    pixel = result.getpixel((60, 40))
    assert pixel[3] == 255
    assert abs(pixel[0] - 127) <= 2
    assert abs(pixel[1] - 128) <= 2
    assert pixel[2] == 0

    hidden = create_layer_from_image(solid(size, (0, 0, 255, 255)), "hidden", tmp_path, order=2, visible=False)
    red_only = composite_layers([top, bottom, hidden], size)
    assert red_only.getpixel((60, 40))[0] >= 120


def test_stamp_demo_is_visible(tmp_path):
    image = Image.new("RGBA", (320, 240), (10, 20, 30, 255))
    stamped = stamp_demo(image, "DEMO ONLY")
    assert stamped.size == image.size
    before = np.array(image)
    after = np.array(stamped)
    diff = np.any(before != after, axis=-1)
    assert diff.sum() > 50
    assert after[diff][:, 3].max() > 0


def test_layer_name_rules(tmp_path):
    with pytest.raises(ValidationError):
        normalize_layer_name("", [])
    with pytest.raises(ValidationError):
        normalize_layer_name("../escape", [])
    with pytest.raises(ValidationError):
        normalize_layer_name("a/b", [])
    with pytest.raises(LayerNameConflict):
        normalize_layer_name("Face", ["face"])
    assert normalize_layer_name("  头 发  ", []) == "头 发"
    assert normalize_layer_name("front hair", ["back hair"]) == "front hair"


def test_sort_by_depth_puts_farthest_at_bottom(tmp_path):
    layers = [
        create_layer_from_image(solid((40, 40), (255, 0, 0, 255)), "near", tmp_path, order=0, depth=0.2),
        create_layer_from_image(solid((40, 40), (0, 255, 0, 255)), "far", tmp_path, order=1, depth=0.8),
        create_layer_from_image(solid((40, 40), (0, 0, 255, 255)), "mid", tmp_path, order=2, depth=0.5),
    ]
    ordered = sort_layers_by_depth(layers)
    assert [layer.name for layer in ordered] == ["far", "mid", "near"]
    assert [layer.order for layer in ordered] == [0, 1, 2]


def test_depth_preview_only_uses_known_depths(tmp_path):
    layers = [
        create_layer_from_image(solid((80, 80), (255, 255, 255, 255)), "far", tmp_path, order=0, depth=0.9),
        create_layer_from_image(solid((80, 80), (255, 255, 255, 255)), "near", tmp_path, order=1, depth=0.1),
    ]
    preview = render_depth_preview(layers, (80, 80))
    assert preview is not None
    assert preview.mode == "RGB"
    assert preview.size == (80, 80)
