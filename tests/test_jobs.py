from __future__ import annotations

import threading
import time

import pytest

from app.errors import JobNotEditable
from app.pipeline.jobs import JobManager


def slow_runner(job, reporter):
    for index in range(60):
        reporter.update(index, "fake", "fake progress")
        reporter.sleep(0.02)


def wait_terminal(manager, job_id, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = manager.get(job_id)
        if job.status in {"SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT"}:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job did not finish: {job.status}")


def test_job_cancel(tmp_path):
    manager = JobManager(slow_runner)
    job = manager.submit(
        mode="demo",
        image_path=tmp_path / "input.png",
        reference_path=None,
        canvas_size=(128, 128),
        work_root=tmp_path / "jobs",
        params={"timeout_s": 10},
    )
    time.sleep(0.15)
    manager.cancel(job.id)
    finished = wait_terminal(manager, job.id)
    assert finished.status == "CANCELLED"
    manager.shutdown()


def test_job_timeout(tmp_path):
    manager = JobManager(slow_runner)
    job = manager.submit(
        mode="demo",
        image_path=tmp_path / "input.png",
        reference_path=None,
        canvas_size=(128, 128),
        work_root=tmp_path / "jobs",
        params={"timeout_s": 0.3},
    )
    finished = wait_terminal(manager, job.id, timeout=3.0)
    assert finished.status == "TIMEOUT"
    assert "超时" in (finished.message or "")
    manager.shutdown()


def test_job_success_and_progress(tmp_path):
    def quick_runner(job, reporter):
        reporter.update(50, "halfway", "halfway")
        reporter.check()

    manager = JobManager(quick_runner)
    job = manager.submit(
        mode="demo",
        image_path=tmp_path / "input.png",
        reference_path=None,
        canvas_size=(64, 64),
        work_root=tmp_path / "jobs",
        params={"timeout_s": 10},
    )
    finished = wait_terminal(manager, job.id, timeout=2.0)
    assert finished.status == "SUCCEEDED"
    assert finished.progress == 100
    assert finished.stage == "done"
    manager.shutdown()


def test_require_success_rejects_queued_job(tmp_path):
    manager = JobManager(slow_runner)
    job = manager.submit(
        mode="demo",
        image_path=tmp_path / "input.png",
        reference_path=None,
        canvas_size=(64, 64),
        work_root=tmp_path / "jobs",
        params={"timeout_s": 10},
    )
    with pytest.raises(JobNotEditable):
        manager.require_success(job.id)
    manager.cancel(job.id)
    wait_terminal(manager, job.id, timeout=2.0)
    manager.shutdown()


def test_shutdown_cancels_active_job_and_returns_bounded_unfinished(tmp_path):
    release = threading.Event()

    def stubborn_runner(job, reporter):
        release.wait(timeout=5)

    manager = JobManager(stubborn_runner)
    job = manager.submit(
        mode="demo",
        image_path=tmp_path / "input.png",
        reference_path=None,
        canvas_size=(64, 64),
        work_root=tmp_path / "jobs",
        params={"timeout_s": 10},
    )
    deadline = time.monotonic() + 2
    while manager.get(job.id).status != "RUNNING" and time.monotonic() < deadline:
        time.sleep(0.01)
    unfinished = manager.shutdown(wait=True, timeout=0.05)
    assert unfinished == [job.id]
    assert manager.get(job.id).cancel_event.is_set()
    release.set()
    manager.get(job.id).future.result(timeout=2)
    assert manager.get(job.id).status == "CANCELLED"
