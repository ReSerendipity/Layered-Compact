from __future__ import annotations

import copy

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
