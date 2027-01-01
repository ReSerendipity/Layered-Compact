"""LAY-01/02：任务落盘恢复、上传/产物 TTL 与容量上限。"""

from __future__ import annotations

import json
import time
from pathlib import Path

from PIL import Image

from app.pipeline.jobs import JobManager
from app.pipeline.layers import create_layer_from_image


def _runner(job, reporter):
    layer = create_layer_from_image(
        Image.new("RGBA", (12, 10), (220, 30, 30, 255)),
        "subject",
        job.work_dir / "layers",
        order=0,
        left=0,
        top=0,
        demo=True,
    )
    job.layers = [layer]
    job.demo = True
    job.engine = "DEMO"
    reporter.update(90, "compose", "done")


def _wait(job, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if job.future is not None and job.future.done():
            return
        time.sleep(0.01)
    raise TimeoutError(job.id)


def test_job_layers_persist_and_restore_for_editing_and_psd_export(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient

    import app.api as api
    from app.main import app

    root = tmp_path / "jobs"
    manager = JobManager(_runner, work_root=root)
    try:
        job = manager.submit(
            mode="demo",
            image_path=tmp_path / "source.png",
            reference_path=None,
            canvas_size=(12, 10),
            params={"timeout_s": 60},
        )
        _wait(job)
        state_file = root / job.id / "job.json"
        assert state_file.is_file()
        state = json.loads(state_file.read_text(encoding="utf-8"))
        assert state["status"] == "SUCCEEDED"
        assert state["layers"][0]["file"].startswith("layers/")
    finally:
        manager.shutdown(wait=False)

    revived = JobManager(_runner, work_root=root)
    try:
        restored = revived.get(job.id)
        assert restored.status == "SUCCEEDED"
        assert len(restored.layers) == 1 and restored.layers[0].path.is_file()
        revived.patch_layer(job.id, restored.layers[0].id, name="body-renamed", visible=False)
        state = json.loads((root / job.id / "job.json").read_text(encoding="utf-8"))
        assert state["layers"][0]["name"] == "body-renamed"
        assert state["layers"][0]["visible"] is False

        monkeypatch.setattr(api, "job_manager", revived)
        client = TestClient(app, base_url="http://127.0.0.1")
        response = client.post(f"/api/jobs/{job.id}/export", json={"format": "psd"})
        assert response.status_code == 200, response.text
        artifact = response.json()["artifact"]
        assert artifact["bytes"] > 0
        assert artifact["verification"]["ok"] is True
    finally:
        revived.shutdown(wait=False)


def test_running_job_is_marked_interrupted_after_restart(tmp_path: Path):
    root = tmp_path / "jobs"
    work_dir = root / "deadbeef0001"
    (work_dir / "layers").mkdir(parents=True)
    layer_file = work_dir / "layers" / "000_a.png"
    Image.new("RGBA", (8, 8), (0, 255, 0, 255)).save(layer_file, "PNG")
    state = {
        "schema_version": 1,
        "job_id": "deadbeef0001",
        "mode": "demo",
        "status": "RUNNING",
        "progress": 40,
        "stage": "compose",
        "message": "running",
        "error": None,
        "demo": True,
        "engine": "DEMO",
        "note": None,
        "canvas": [8, 8],
        "params": {},
        "created_at": "2026-01-01T00:00:00+00:00",
        "started_at": "2026-01-01T00:00:01+00:00",
        "finished_at": None,
        "layers_version": 0,
        "image_path": str(work_dir / "missing.png"),
        "reference_path": None,
        "layers": [
            {
                "id": "abc123",
                "name": "a",
                "order": 0,
                "visible": True,
                "file": "layers/000_a.png",
                "left": 0,
                "top": 0,
                "width": 8,
                "height": 8,
                "demo": True,
                "depth": None,
                "semantic": "a",
                "meta": {},
            }
        ],
    }
    (work_dir / "job.json").write_text(json.dumps(state), encoding="utf-8")

    manager = JobManager(_runner, work_root=root)
    try:
        job = manager.get("deadbeef0001")
        assert job.status == "FAILED"
        assert job.error["code"] == "JOB_INTERRUPTED"
        assert job.layers and job.layers[0].path.is_file()
        saved = json.loads((work_dir / "job.json").read_text(encoding="utf-8"))
        assert saved["status"] == "FAILED"
    finally:
        manager.shutdown(wait=False)


def test_upload_and_artifact_ttl_capacity(tmp_path: Path, monkeypatch):
    import app.api as api

    monkeypatch.setattr(api, "UPLOAD_TTL_SECONDS", 10)
    monkeypatch.setattr(api, "MAX_UPLOADS", 2)
    monkeypatch.setattr(api, "ARTIFACT_TTL_SECONDS", 10)
    monkeypatch.setattr(api, "MAX_ARTIFACTS", 2)
    uploads: dict[str, api.UploadRecord] = {}
    artifacts: dict[str, api.ArtifactRecord] = {}
    monkeypatch.setattr(api, "_uploads", uploads)
    monkeypatch.setattr(api, "_artifacts", artifacts)

    paths = []
    for index in range(3):
        path = tmp_path / f"u{index}.png"
        path.write_bytes(b"x")
        paths.append(path)
        uploads[f"u{index}"] = api.UploadRecord(
            id=f"u{index}",
            path=path,
            width=1,
            height=1,
            format="PNG",
            bytes=1,
            sha256="0" * 64,
            role="source",
            original_name="a.png",
            created_at=195 + index,
        )
    stale_artifact = tmp_path / "old.psd"
    stale_artifact.write_bytes(b"psd")
    artifacts["a0"] = api.ArtifactRecord(
        id="a0",
        path=stale_artifact,
        filename="old.psd",
        content_type="image/vnd.adobe.photoshop",
        bytes=3,
        job_id="j",
        format="psd",
        created_at=1,
    )

    api._prune_state(now=200)
    assert set(uploads) == {"u1", "u2"}
    assert not paths[0].exists() and paths[1].exists()
    assert artifacts == {} and not stale_artifact.exists()


def test_startup_cleanup_removes_stale_orphans(tmp_path: Path, monkeypatch):
    import app.api as api

    upload_dir = tmp_path / "uploads"
    artifact_dir = tmp_path / "artifacts"
    job_dir = tmp_path / "jobs"
    upload_dir.mkdir()
    artifact_dir.mkdir()
    job_dir.mkdir()
    monkeypatch.setattr(api, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(api, "ARTIFACT_DIR", artifact_dir)
    monkeypatch.setattr(api, "JOB_DIR", job_dir)
    monkeypatch.setattr(api, "_uploads", {})
    monkeypatch.setattr(api, "_artifacts", {})

    old = upload_dir / "old.png"
    fresh = upload_dir / "fresh.png"
    old.write_bytes(b"old")
    fresh.write_bytes(b"fresh")
    stale_time = time.time() - 48 * 3600
    import os

    os.utime(old, (stale_time, stale_time))
    report = api.startup_cleanup()
    assert report["removed"] == 1
    assert not old.exists() and fresh.exists()
