"""Test bootstrap: isolate the workspace and force model preflight to NOT_READY."""
from __future__ import annotations

import io
import os
import tempfile

import pytest
from PIL import Image, ImageDraw

_TMP_WORKSPACE = tempfile.mkdtemp(prefix="layerforge_test_ws_")
os.environ["LAYERFORGE_WORKSPACE"] = _TMP_WORKSPACE
for name in (
    "LAYERFORGE_SEETHROUGH_HOME",
    "LAYERFORGE_SEETHROUGH_PYTHON",
    "LAYERFORGE_LAYERDIFF_PATH",
    "LAYERFORGE_MARIGOLD_PATH",
    "LAYERFORGE_SAM_BODY_PATH",
    "LAYERFORGE_QWEN_LAYERED_PATH",
):
    os.environ.pop(name, None)


def make_png_bytes(width: int = 320, height: int = 240, color=(220, 80, 60, 255)) -> bytes:
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([10, 10, width - 10, height - 10], radius=12, fill=color)
    draw.ellipse([width // 4, height // 4, width * 3 // 4, height * 3 // 4], fill=(60, 160, 200, 200))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def png_bytes() -> bytes:
    return make_png_bytes()


def upload_png(client, content: bytes, role: str = "source") -> dict:
    response = client.post(
        "/api/uploads",
        files={"file": ("sample.png", content, "image/png")},
        data={"role": role},
    )
    assert response.status_code == 201, response.text
    return response.json()
