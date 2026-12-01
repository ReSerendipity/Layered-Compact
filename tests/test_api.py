from __future__ import annotations

import io
import time

from PIL import Image, ImageDraw


def make_png_bytes(width: int = 320, height: int = 240, color=(220, 80, 60, 255)) -> bytes:
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([10, 10, width - 10, height - 10], radius=12, fill=color)
    draw.ellipse([width // 4, height // 4, width * 3 // 4, height * 3 // 4], fill=(60, 160, 200, 200))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def upload(client, content: bytes, role: str = "source", filename: str = "sample.png"):
    return client.post(
        "/api/uploads",
        files={"file": (filename, content, "image/png")},
        data={"role": role},
    )


def wait_job(client, job_id, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200, response.text
        job = response.json()
        if job["status"] in {"SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish in time")


def test_health_and_model_not_ready(client):
    health = client.get("/api/health")
    assert health.status_code == 200
    payload = health.json()
    assert payload["mode"] == "CODE_READY_MODEL_UNTESTED"
    assert payload["models"]["seethrough"] == "NOT_READY"
    assert payload["models"]["demo"] == "READY"

    models = client.get("/api/models").json()
    seethrough = next(item for item in models["models"] if item["id"] == "seethrough")
    assert seethrough["state"] == "NOT_READY"
    assert seethrough["weights"]
    assert all(weight["present"] is False for weight in seethrough["weights"])
    assert seethrough["total_size_gb"] > 10

    load = client.post("/api/models/seethrough/load")
    assert load.status_code == 409
    error = load.json()["error"]
    assert error["code"] == "MODEL_NOT_READY"
    assert error["details"]["missing"]

    demo = client.post("/api/models/demo/load")
    assert demo.status_code == 200
    assert demo.json()["state"] == "READY"


def test_upload_validation(client):
    bad_type = upload(client, b"hello world", filename="note.txt")
    assert bad_type.status_code == 415
    assert bad_type.json()["error"]["code"] == "UNSUPPORTED_IMAGE"

    fake_png = upload(client, b"\x89PNG\r\n\x1a\nnot really a png")
    assert fake_png.status_code == 400
    assert fake_png.json()["error"]["code"] == "INVALID_IMAGE"

    tiny = io.BytesIO()
    Image.new("RGBA", (32, 32), (255, 0, 0, 255)).save(tiny, "PNG")
    small = upload(client, tiny.getvalue())
    assert small.status_code == 400
    assert small.json()["error"]["code"] == "INVALID_IMAGE"

    valid = upload(client, make_png_bytes(320, 240))
    assert valid.status_code == 201
    record = valid.json()
    assert record["width"] == 320
    assert record["height"] == 240
    assert record["role"] == "source"

    image = client.get(record["url"])
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/png"

    reference = upload(client, make_png_bytes(160, 160), role="reference")
    assert reference.status_code == 201
    assert reference.json()["role"] == "reference"


def test_seethrough_job_rejected_without_weights(client):
    source = upload(client, make_png_bytes(256, 256)).json()
    response = client.post(
        "/api/jobs",
        json={"upload_id": source["upload_id"], "mode": "seethrough"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "MODEL_NOT_READY"


def test_demo_job_full_flow_and_psd_export(client):
    source = upload(client, make_png_bytes(512, 512)).json()
    reference = upload(client, make_png_bytes(256, 256), role="reference").json()
    response = client.post(
        "/api/jobs",
        json={
            "upload_id": source["upload_id"],
            "reference_upload_id": reference["upload_id"],
            "mode": "demo",
            "params": {"resolution": 1024, "steps": 20, "seed": 7},
        },
    )
    assert response.status_code == 202, response.text
    created = response.json()
    assert created["reference"]["upload_id"] == reference["upload_id"]

    job = wait_job(client, created["job_id"])
    assert job["status"] == "SUCCEEDED", job
    assert job["demo"] is True
    assert job["engine"] == "DEMO"
    assert job["layer_count"] >= 5
    assert job["canvas"] == {"width": 512, "height": 512}

    layers_payload = client.get(f"/api/jobs/{job['job_id']}/layers").json()
    assert layers_payload["demo"] is True
    assert "不代表真实拆层" in layers_payload["demo_notice"]
    layers = layers_payload["layers"]
    assert len(layers) >= 5
    assert all(layer["demo"] is True for layer in layers)
    assert all(layer["name"].startswith("DEMO_") for layer in layers)

    first = layers[0]
    renamed = client.patch(
        f"/api/jobs/{job['job_id']}/layers/{first['id']}",
        json={"name": "DEMO_renamed"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["layer"]["name"] == "DEMO_renamed"

    second = layers[1]
    conflict = client.patch(
        f"/api/jobs/{job['job_id']}/layers/{second['id']}",
        json={"name": "DEMO_renamed"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "LAYER_NAME_CONFLICT"

    hidden = client.patch(
        f"/api/jobs/{job['job_id']}/layers/{first['id']}",
        json={"visible": False},
    )
    assert hidden.status_code == 200
    assert hidden.json()["layer"]["visible"] is False

    ids = [layer["id"] for layer in layers]
    reorder = client.put(
        f"/api/jobs/{job['job_id']}/layers/order",
        json={"ids": list(reversed(ids))},
    )
    assert reorder.status_code == 200
    assert reorder.json()["layers"][0]["id"] == ids[-1]

    layer_png = client.get(f"/api/jobs/{job['job_id']}/layers/{first['id']}/png")
    assert layer_png.status_code == 200
    assert len(layer_png.content) > 100
    image = Image.open(io.BytesIO(layer_png.content))
    assert image.size == (first["width"], first["height"])

    composite = client.get(f"/api/jobs/{job['job_id']}/composite.png")
    assert composite.status_code == 200
    assert composite.headers["x-layered-demo"] == "true"
    image = Image.open(io.BytesIO(composite.content))
    assert image.size == (512, 512)

    depth = client.get(f"/api/jobs/{job['job_id']}/depth.png")
    assert depth.status_code == 200
    assert depth.headers["x-layered-demo"] == "true"

    sorted_payload = client.post(f"/api/jobs/{job['job_id']}/sort-by-depth")
    assert sorted_payload.status_code == 200
    depths = [layer["depth"] for layer in sorted_payload.json()["layers"]]
    assert depths == sorted(depths, reverse=True)

    png_export = client.post(f"/api/jobs/{job['job_id']}/export", json={"format": "png"})
    assert png_export.status_code == 200, png_export.text
    artifact = png_export.json()["artifact"]
    assert artifact["filename"].startswith("DEMO_")
    assert client.get(artifact["url"]).status_code == 200

    psd_export = client.post(f"/api/jobs/{job['job_id']}/export", json={"format": "psd"})
    assert psd_export.status_code == 200, psd_export.text
    psd_artifact = psd_export.json()["artifact"]
    assert psd_artifact["filename"].endswith(".psd")
    assert psd_artifact["verification"]["ok"] is True
    assert psd_artifact["verification"]["layer_count"] == len(layers)
    download = client.get(psd_artifact["url"])
    assert download.status_code == 200
    assert len(download.content) > 1000


def test_repeated_png_exports_do_not_overwrite_old_artifact(client):
    source = upload(client, make_png_bytes(320, 240)).json()
    created = client.post("/api/jobs", json={"upload_id": source["upload_id"], "mode": "demo"}).json()
    job = wait_job(client, created["job_id"])
    assert job["status"] == "SUCCEEDED"

    first = client.post(f"/api/jobs/{job['job_id']}/export", json={"format": "png"}).json()["artifact"]
    first_bytes = client.get(first["url"]).content
    second = client.post(f"/api/jobs/{job['job_id']}/export", json={"format": "png"}).json()["artifact"]
    assert first["artifact_id"] != second["artifact_id"]
    assert first["filename"] != second["filename"]
    assert client.get(first["url"]).content == first_bytes
    assert client.get(second["url"]).status_code == 200
    current = client.get(f"/api/jobs/{job['job_id']}").json()
    assert {first["artifact_id"], second["artifact_id"]} <= {item["artifact_id"] for item in current["artifacts"]}


def test_psd_verification_failure_branch(client, monkeypatch):
    import app.api as api

    source = upload(client, make_png_bytes(320, 240)).json()
    created = client.post("/api/jobs", json={"upload_id": source["upload_id"], "mode": "demo"}).json()
    job = wait_job(client, created["job_id"])
    assert job["status"] == "SUCCEEDED"
    valid = client.post(f"/api/jobs/{job['job_id']}/export", json={"format": "psd"})
    assert valid.status_code == 200, valid.text
    valid_artifact = valid.json()["artifact"]

    monkeypatch.setattr(
        api,
        "verify_psd",
        lambda path, layers, size: {"ok": False, "checks": [{"name": "forced_failure", "ok": False}]},
    )
    response = client.post(f"/api/jobs/{job['job_id']}/export", json={"format": "psd"})
    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "PSD_VERIFY_FAILED"
    assert error["details"]["verification"]["ok"] is False

    current = client.get(f"/api/jobs/{job['job_id']}").json()
    assert [item["artifact_id"] for item in current["artifacts"]] == [valid_artifact["artifact_id"]]
    assert client.get(valid_artifact["url"]).status_code == 200


def test_job_input_validation(client):
    missing = client.post("/api/jobs", json={"upload_id": "does-not-exist", "mode": "demo"})
    assert missing.status_code == 404

    source = upload(client, make_png_bytes(256, 256)).json()
    invalid_params = client.post(
        "/api/jobs",
        json={
            "upload_id": source["upload_id"],
            "mode": "demo",
            "params": {"resolution": 999},
        },
    )
    assert invalid_params.status_code == 422
    assert invalid_params.json()["error"]["code"] == "VALIDATION_ERROR"

    wrong_reference = client.post(
        "/api/jobs",
        json={
            "upload_id": source["upload_id"],
            "reference_upload_id": source["upload_id"],
            "mode": "demo",
        },
    )
    assert wrong_reference.status_code == 422
