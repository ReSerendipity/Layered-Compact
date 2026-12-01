"""Test bootstrap: isolate the workspace and force model preflight to NOT_READY."""
from __future__ import annotations

import io
import os
import tempfile

import pytest
from PIL import Image, ImageDraw

_TMP_WORKSPACE = tempfile.mkdtemp(prefix="layered_test_ws_")
os.environ["LAYERED_WORKSPACE"] = _TMP_WORKSPACE
os.environ["LAYERED_ENGINE_LOCK"] = os.path.join(_TMP_WORKSPACE, ".engine.lock")
os.environ["LAYERED_CLI_RESULTS"] = os.path.join(_TMP_WORKSPACE, "cli-results")
# Point every model path at a temporary, empty location so the suite asserts the
# NOT_READY contract even on a machine that has real weights under models/.
_EMPTY = os.path.join(_TMP_WORKSPACE, "no-models")
for name in (
    "LAYERED_SEETHROUGH_HOME",
    "LAYERED_LAYERDIFF_PATH",
    "LAYERED_MARIGOLD_PATH",
    "LAYERED_SAM_BODY_PATH",
    "LAYERED_QWEN_LAYERED_PATH",
    "LAYERED_NF4_LAYERDIFF_PATH",
    "LAYERED_NF4_MARIGOLD_PATH",
):
    os.environ[name] = os.path.join(_EMPTY, name.lower())
os.environ.pop("LAYERED_SEETHROUGH_PYTHON", None)
# Pin the LaMa checkpoint probe too, so optional TBLR state does not depend on
# the test host's torch.hub cache.
os.environ["LAYERED_LAMA_CKPT"] = os.path.join(_EMPTY, "lama_large_512px.ckpt")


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
