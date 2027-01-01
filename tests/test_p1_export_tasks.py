"""LAY-04/05：后台 PSD 导出任务与 PNG 批量 ZIP。"""

from __future__ import annotations

import io
import time
import zipfile

from tests.conftest import make_png_bytes, upload_png


def _demo_job(client):
    client.post("/api/models/demo/load")
    upload = upload_png(client, make_png_bytes())
    response = client.post(
        "/api/jobs",
        json={"upload_id": upload["upload_id"], "mode": "demo", "params": {}},
    )
    assert response.status_code == 202, response.text
    job = response.json()
    for _ in range(60):
        current = client.get(f"/api/jobs/{job['job_id']}").json()
        if current["status"] in {"SUCCEEDED", "FAILED"}:
            return current
        time.sleep(0.05)
    raise AssertionError("demo job did not finish")


def test_export_suffix_comes_from_whitelist():
    """CWE-22 回归：落盘后缀只来自固定白名单，未知格式直接拒绝，不把请求值拼进路径。"""
    import pytest

    from app.api import _export_suffix
    from app.errors import ValidationError

    assert _export_suffix("png") == "png"
    assert _export_suffix("psd") == "psd"
    for bad in ("", "exe", "PNG", "../evil", "png/../../x"):
        with pytest.raises(ValidationError):
            _export_suffix(bad)


def test_background_psd_export_reports_progress(client):
    job = _demo_job(client)
    created = client.post(f"/api/jobs/{job['job_id']}/exports", json={"format": "psd"})
    assert created.status_code == 202, created.text
    export_id = created.json()["export_id"]
    for _ in range(60):
        state = client.get(f"/api/exports/{export_id}").json()
        if state["status"] in {"done", "error", "canceled"}:
            break
        time.sleep(0.05)
    assert state["status"] == "done", state
    assert state["progress"] == 100
    assert state["artifact"]["format"] == "psd"
    assert state["artifact"]["verification"]["ok"] is True


def test_png_batch_zip_layers_and_composite(client):
    job = _demo_job(client)
    layers = client.post(f"/api/jobs/{job['job_id']}/export/pngs", json={"scope": "layers"})
    assert layers.status_code == 200, layers.text
    with zipfile.ZipFile(io.BytesIO(layers.content)) as archive:
        names = archive.namelist()
        assert names and all(name.endswith(".png") for name in names)
    composite = client.post(f"/api/jobs/{job['job_id']}/export/pngs", json={"scope": "composite"})
    assert composite.status_code == 200, composite.text
    with zipfile.ZipFile(io.BytesIO(composite.content)) as archive:
        assert archive.namelist() == ["composite.png"]
