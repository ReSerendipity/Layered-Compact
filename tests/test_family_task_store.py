from __future__ import annotations

from PIL import Image

from app.pipeline.jobs import JobManager


def _noop(job, reporter):
    reporter.update(100, "done", "ok")


def test_job_manager_mirrors_tasks_for_pagination(tmp_path):
    manager = JobManager(_noop, work_root=tmp_path, restore=False)
    image = tmp_path / "input.png"
    Image.new("RGB", (8, 8), "white").save(image)
    job = manager.submit(
        mode="demo",
        image_path=image,
        reference_path=None,
        canvas_size=(8, 8),
        params={"demo": True},
    )
    page = manager.list_page(limit=1)
    assert page["total"] >= 1
    assert page["items"][0]["task_id"] == job.id
    assert page["items"][0]["status"] in {"pending", "running", "done", "failed"}
