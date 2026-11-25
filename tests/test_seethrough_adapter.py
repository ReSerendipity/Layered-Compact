from __future__ import annotations

import os
from pathlib import Path

from PIL import Image, ImageDraw

from app.adapters.seethrough import SeeThroughAdapter
from app.pipeline.layers import create_layer_from_image
from app.pipeline.psd_export import export_psd


def test_read_psd_returns_layers_and_canvas(tmp_path: Path) -> None:
    size = (180, 140)
    source_dir = tmp_path / "src"
    layers = []
    for order, (box, name) in enumerate((([10, 10, 90, 90], "back hair"), ([60, 40, 160, 130], "face"))):
        image = Image.new("RGBA", size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.ellipse(box, fill=(30 + order * 90, 120, 160, 255))
        layers.append(create_layer_from_image(image, name, source_dir, order=order))
    psd_path = tmp_path / "sample.psd"
    export_psd(psd_path, layers, size)

    read_layers, depth_psd, canvas = SeeThroughAdapter(registry=None)._read_psd(  # type: ignore[arg-type]
        psd_path, tmp_path / "out"
    )

    assert canvas == size
    assert depth_psd is None
    assert [layer.name for layer in read_layers] == ["back hair", "face"]
    assert read_layers[0].left == 10 and read_layers[0].top == 10


def test_engine_env_puts_common_on_pythonpath(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "see-through"
    (repo / "common").mkdir(parents=True)
    monkeypatch.setenv("PYTHONPATH", os.path.join(tmp_path, "existing"))

    env = SeeThroughAdapter._engine_env(repo)

    parts = env["PYTHONPATH"].split(os.pathsep)
    assert parts[0] == str(repo / "common")
    assert parts[1] == os.path.join(tmp_path, "existing")
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PYTHONUNBUFFERED"] == "1"


def test_engine_env_without_preexisting_pythonpath(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "see-through"
    (repo / "common").mkdir(parents=True)
    monkeypatch.delenv("PYTHONPATH", raising=False)

    env = SeeThroughAdapter._engine_env(repo)

    assert env["PYTHONPATH"] == str(repo / "common")
