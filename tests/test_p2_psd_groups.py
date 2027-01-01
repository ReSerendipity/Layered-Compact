"""LAY-06：PSD 图层组结构与可选命名模板。"""

from __future__ import annotations

from PIL import Image

from app.pipeline.layers import create_layer_from_image
from app.pipeline.psd_export import export_psd, verify_psd


def test_psd_groups_and_naming_template(tmp_path, monkeypatch):
    size = (64, 64)
    a = create_layer_from_image(
        Image.new("RGBA", size, (255, 0, 0, 255)), "face", tmp_path, order=0, group="Person"
    )
    b = create_layer_from_image(
        Image.new("RGBA", size, (0, 0, 255, 255)), "sky", tmp_path, order=1, group="Background"
    )
    c = create_layer_from_image(
        Image.new("RGBA", size, (0, 255, 0, 255)), "logo", tmp_path, order=2
    )
    monkeypatch.setenv("LAYERED_PSD_NAME_TEMPLATE", "{order:02d}_{name}")
    path = tmp_path / "grouped.psd"
    export_psd(path, [a, b, c], size)
    report = verify_psd(path, [a, b, c], size)
    assert report["ok"] is True, report
    groups = next(item for item in report["checks"] if item["name"] == "layer_groups")
    assert groups["actual"] == ["Background", "Person"]
    assert next(item for item in report["checks"] if item["name"] == "layer_names")["ok"] is True
