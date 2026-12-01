from __future__ import annotations

import copy
from pathlib import Path

from PIL import Image, ImageDraw
from psd_tools import PSDImage

from app.pipeline.layers import create_layer_from_image
from app.pipeline.psd_export import export_psd, verify_psd


def _shape(size, drawer):
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    drawer(draw, size)
    return image


def build_layers(tmp_path, size=(200, 160)):
    width, height = size
    layers = [
        create_layer_from_image(
            _shape(size, lambda d, s: d.ellipse([10, 10, s[0] - 10, s[1] - 20], fill=(30, 120, 120, 255))),
            "back hair",
            tmp_path,
            order=0,
            depth=0.9,
        ),
        create_layer_from_image(
            _shape(size, lambda d, s: d.ellipse([60, 30, s[0] - 60, s[1] - 40], fill=(250, 220, 200, 255))),
            "face",
            tmp_path,
            order=1,
            depth=0.5,
        ),
        create_layer_from_image(
            _shape(
                size,
                lambda d, s: (
                    d.ellipse([80, 60, 100, 80], fill=(20, 20, 20, 255)),
                    d.ellipse([120, 60, 140, 80], fill=(20, 20, 20, 255)),
                ),
            ),
            "eyes",
            tmp_path,
            order=2,
            depth=0.4,
        ),
        create_layer_from_image(
            _shape(size, lambda d, s: d.rectangle([20, 120, 60, 150], fill=(240, 190, 40, 255))),
            "hidden accessory",
            tmp_path,
            order=3,
            visible=False,
            depth=0.3,
        ),
    ]
    return layers


def _rewrite_with_pixel_change(path: Path, layer_index: int, point: tuple[int, int], color: tuple[int, int, int, int]) -> None:
    source = PSDImage.open(str(path))
    rewritten = PSDImage.new(mode="RGBA", size=source.size, depth=8)
    for index, layer in enumerate(source):
        image = layer.topil().convert("RGBA")
        if index == layer_index:
            image.putpixel(point, color)
        created = rewritten.create_pixel_layer(image, name=layer.name, top=layer.top, left=layer.left)
        created.visible = bool(layer.visible)
    rewritten.save(str(path))


def test_psd_export_reopen_structure(tmp_path):
    size = (200, 160)
    layers = build_layers(tmp_path, size)
    path = tmp_path / "out.psd"
    export_psd(path, layers, size)
    assert path.is_file()

    report = verify_psd(path, layers, size)
    assert report["ok"] is True, report
    names = {check["name"] for check in report["checks"]}
    assert {"canvas_size", "layer_count", "layer_names", "layer_bbox", "layer_visibility", "alpha_channel", "alpha_transparency", "composite_sample"} <= names
    assert report["layer_count"] == 4
    assert report["psd_size"] == [200, 160]

    reopened = PSDImage.open(str(path))
    assert reopened.size == (200, 160)
    assert [layer.name for layer in reopened] == ["back hair", "face", "eyes", "hidden accessory"]
    hidden = list(reopened)[3]
    assert hidden.visible is False
    alpha = (list(reopened)[0].numpy() * 255).round().astype("uint8")[..., 3]
    assert int(alpha.min()) == 0
    assert int(alpha.max()) == 255


def test_psd_verification_detects_wrong_name(tmp_path):
    size = (200, 160)
    layers = build_layers(tmp_path, size)
    path = tmp_path / "out.psd"
    export_psd(path, layers, size)

    wrong = [copy.copy(layer) for layer in layers]
    wrong[0].name = "definitely wrong"
    report = verify_psd(path, wrong, size)
    assert report["ok"] is False
    name_check = next(item for item in report["checks"] if item["name"] == "layer_names")
    assert name_check["ok"] is False
    assert "definitely wrong" in name_check["expected"]


def test_psd_verification_detects_wrong_canvas(tmp_path):
    size = (200, 160)
    layers = build_layers(tmp_path, size)
    path = tmp_path / "out.psd"
    export_psd(path, layers, size)
    report = verify_psd(path, layers, (300, 200))
    assert report["ok"] is False
    canvas_check = next(item for item in report["checks"] if item["name"] == "canvas_size")
    assert canvas_check["ok"] is False


def test_corrupt_psd_returns_verification_failure(tmp_path):
    path = tmp_path / "broken.psd"
    path.write_bytes(b"this is not a PSD")
    report = verify_psd(path, [], (16, 16))
    assert report["ok"] is False
    checks = {item["name"]: item["ok"] for item in report["checks"]}
    assert checks["psd_open"] is False
    assert checks["psd_read"] is False


def test_fully_opaque_psd_passes_alpha_checks(tmp_path):
    size = (64, 48)
    layer = create_layer_from_image(Image.new("RGBA", size, (20, 40, 60, 255)), "opaque", tmp_path)
    path = tmp_path / "opaque.psd"
    export_psd(path, [layer], size)
    report = verify_psd(path, [layer], size)
    assert report["ok"] is True, report
    checks = {item["name"]: item["ok"] for item in report["checks"]}
    assert checks["alpha_channel"] is True
    assert checks["alpha_transparency"] is True
    assert checks["layer_pixels"] is True


def test_rgb_psd_cannot_pass_by_synthesized_alpha(tmp_path):
    size = (64, 48)
    source = create_layer_from_image(Image.new("RGBA", size, (20, 40, 60, 255)), "opaque", tmp_path)
    psd = PSDImage.new(mode="RGB", size=size, depth=8)
    psd.create_pixel_layer(Image.new("RGB", size, (20, 40, 60)), name="opaque")
    path = tmp_path / "rgb.psd"
    psd.save(str(path))
    report = verify_psd(path, [source], size)
    assert report["ok"] is False
    checks = {item["name"]: item["ok"] for item in report["checks"]}
    assert checks["alpha_channel"] is False
    assert checks["layer_pixels"] is False


def test_hidden_layer_pixel_tampering_is_detected(tmp_path):
    size = (200, 160)
    layers = build_layers(tmp_path, size)
    path = tmp_path / "out.psd"
    export_psd(path, layers, size)
    _rewrite_with_pixel_change(path, 3, (10, 10), (230, 25, 25, 255))

    report = verify_psd(path, layers, size)
    assert report["ok"] is False
    assert next(item for item in report["checks"] if item["name"] == "layer_pixels")["ok"] is False


def test_non_sampled_visible_pixel_tampering_is_detected(tmp_path):
    size = (200, 160)
    layers = build_layers(tmp_path, size)
    path = tmp_path / "out.psd"
    export_psd(path, layers, size)
    _rewrite_with_pixel_change(path, 0, (2, 2), (230, 25, 25, 255))

    report = verify_psd(path, layers, size)
    assert report["ok"] is False
    assert next(item for item in report["checks"] if item["name"] == "layer_pixels")["ok"] is False
