"""In-memory job queue with progress, cancellation and timeout."""
from __future__ import annotations

import threading
import time
import traceback
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_futures
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from app.errors import AppError, JobNotEditable, NotFound, ValidationError
from app.pipeline.layers import Layer, normalize_layer_name, reorder_layers, sort_layers_by_depth

TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT"}


class JobCancelled(Exception):
    pass


class JobTimeout(Exception):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Job:
    id: str
    mode: str
    status: str
    progress: int
    stage: str
    message: str
    image_path: Path
    reference_path: Path | None
    canvas_size: tuple[int, int]
    work_dir: Path
    params: dict
    created_at: str = field(default_factory=utc_now)
    started_at: str | None = None
    finished_at: str | None = None
    error: dict | None = None
    layers: list[Layer] = field(default_factory=list)
    artifacts: list[dict] = field(default_factory=list)
    demo: bool = False
    engine: str = "NONE"
    note: str | None = None
    layers_version: int = 0
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    future: Future | None = field(default=None, repr=False)

    def to_dict(self) -> dict:
        return {
            "job_id": self.id,
            "mode": self.mode,
            "status": self.status,
            "progress": self.progress,
            "stage": self.stage,
            "message": self.message,
            "error": self.error,
            "demo": self.demo,
            "engine": self.engine,
            "note": self.note,
            "canvas": {"width": self.canvas_size[0], "height": self.canvas_size[1]},
            "layer_count": len(self.layers),
            "layers_version": self.layers_version,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "params": self.params,
            "artifacts": list(self.artifacts),
        }


class ProgressReporter:
    def __init__(self, job: Job, deadline: float):
        self.job = job
        self.deadline = deadline

    def update(self, progress: int, stage: str, message: str = "") -> None:
        with self.job.lock:
            self.job.progress = max(0, min(99, int(progress)))
            self.job.stage = stage
            if message:
                self.job.message = message

    def check(self) -> None:
        if self.job.cancel_event.is_set():
            raise JobCancelled()
        if time.monotonic() > self.deadline:
            raise JobTimeout()

    def sleep(self, seconds: float) -> None:
        end = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end:
            self.check()
            time.sleep(min(0.05, end - time.monotonic()))


class JobManager:
    def __init__(self, runner: Callable[[Job, ProgressReporter], None], max_workers: int = 1):
        self._runner = runner
        self._jobs: dict[str, Job] = {}
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="layered-job")

    def submit(
        self,
        *,
        mode: str,
        image_path: Path,
        reference_path: Path | None,
        canvas_size: tuple[int, int],
        work_root: Path,
        params: dict,
    ) -> Job:
        job_id = uuid.uuid4().hex[:12]
        work_dir = work_root / job_id
        work_dir.mkdir(parents=True, exist_ok=True)
        job = Job(
            id=job_id,
            mode=mode,
            status="QUEUED",
            progress=0,
            stage="queued",
            message="任务已排队",
            image_path=image_path,
            reference_path=reference_path,
            canvas_size=canvas_size,
            work_dir=work_dir,
            params=params,
        )
        with self._lock:
            self._jobs[job_id] = job
        job.future = self._executor.submit(self._execute, job)
        return job

    def get(self, job_id: str) -> Job:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise NotFound(f"任务不存在: {job_id}")
        return job

    def list_jobs(self) -> list[dict]:
        with self._lock:
            jobs = list(self._jobs.values())
        return [job.to_dict() for job in sorted(jobs, key=lambda item: item.created_at)]

    def cancel(self, job_id: str) -> Job:
        job = self.get(job_id)
        with job.lock:
            if job.status in TERMINAL:
                raise JobNotEditable(f"任务已结束，无法取消: {job.status}")
            job.cancel_event.set()
            job.message = "正在取消…"
        if job.status == "QUEUED" and job.future is not None and job.future.cancel():
            with job.lock:
                job.status = "CANCELLED"
                job.stage = "cancelled"
                job.message = "任务在排队阶段被取消"
                job.finished_at = utc_now()
        return job

    def cancel_all(self) -> list[str]:
        """Request cancellation of every non-terminal job and return their ids."""
        cancelled: list[str] = []
        with self._lock:
            jobs = list(self._jobs.values())
        for job in jobs:
            with job.lock:
                if job.status in TERMINAL:
                    continue
                job.cancel_event.set()
                job.message = "正在取消…"
                queued = job.status == "QUEUED"
                cancelled.append(job.id)
            if queued and job.future is not None and job.future.cancel():
                with job.lock:
                    job.status = "CANCELLED"
                    job.stage = "cancelled"
                    job.message = "任务在排队阶段被取消"
                    job.finished_at = utc_now()
        return cancelled

    def _execute(self, job: Job) -> None:
        if job.cancel_event.is_set():
            self._finish(job, "CANCELLED", "cancelled", "任务在启动前被取消")
            return
        timeout_s = float(job.params.get("timeout_s", 900))
        deadline = time.monotonic() + timeout_s
        with job.lock:
            job.status = "RUNNING"
            job.started_at = utc_now()
            job.stage = "start"
            job.message = "任务开始"
            job.progress = 1
        reporter = ProgressReporter(job, deadline)
        try:
            self._runner(job, reporter)
            reporter.check()
            if job.cancel_event.is_set():
                self._finish(job, "CANCELLED", "cancelled", "任务被取消")
            else:
                self._finish(job, "SUCCEEDED", "done", "任务完成")
        except JobCancelled:
            self._finish(job, "CANCELLED", "cancelled", "任务被取消")
        except JobTimeout:
            self._finish(job, "TIMEOUT", "timeout", f"任务超过 {timeout_s:.0f}s 超时")
        except AppError as exc:
            self._finish_error(job, exc.code, exc.message, exc.details)
        except Exception as exc:  # noqa: BLE001 - boundary of a background worker
            log_path = job.work_dir / "error.log"
            try:
                log_path.write_text(traceback.format_exc(), encoding="utf-8")
            except OSError:
                pass
            self._finish_error(job, "JOB_FAILED", f"{type(exc).__name__}: {exc}", {"log": str(log_path)})

    def _finish(self, job: Job, status: str, stage: str, message: str) -> None:
        with job.lock:
            job.status = status
            job.stage = stage
            job.message = message
            job.finished_at = utc_now()
            if status == "SUCCEEDED":
                job.progress = 100

    def _finish_error(self, job: Job, code: str, message: str, details=None) -> None:
        with job.lock:
            job.status = "FAILED"
            job.stage = "failed"
            job.message = message
            job.error = {"code": code, "message": message}
            if details is not None:
                job.error["details"] = details
            job.finished_at = utc_now()

    def require_success(self, job_id: str) -> Job:
        job = self.get(job_id)
        with job.lock:
            if job.status != "SUCCEEDED" or not job.layers:
                raise JobNotEditable(f"任务尚未成功完成，当前状态: {job.status}")
            return job

    def patch_layer(self, job_id: str, layer_id: str, *, name: str | None, visible: bool | None) -> Layer:
        job = self.require_success(job_id)
        with job.lock:
            layer = next((item for item in job.layers if item.id == layer_id), None)
            if layer is None:
                raise NotFound(f"图层不存在: {layer_id}")
            if name is not None:
                others = [item.name for item in job.layers if item.id != layer_id]
                layer.name = normalize_layer_name(name, others)
            if visible is not None:
                layer.visible = bool(visible)
            job.layers_version += 1
            return layer

    def reorder(self, job_id: str, ids: list[str]) -> list[Layer]:
        job = self.require_success(job_id)
        with job.lock:
            job.layers = reorder_layers(job.layers, ids)
            job.layers_version += 1
            return job.layers

    def sort_by_depth(self, job_id: str) -> list[Layer]:
        job = self.require_success(job_id)
        with job.lock:
            if not any(layer.depth is not None for layer in job.layers):
                raise ValidationError("当前任务没有深度数据")
            job.layers = sort_layers_by_depth(job.layers)
            job.layers_version += 1
            return job.layers

    def shutdown(self, wait: bool = True, timeout: float | None = 10.0) -> list[str]:
        """Cancel active work and wait only up to ``timeout`` seconds.

        The returned ids are jobs whose worker threads have not finished.  This
        is a bounded wait only: it does not guarantee forced termination of
        non-daemon worker threads.  A subsequent call is safe;
        ``ThreadPoolExecutor`` permits repeated shutdown.
        """
        self.cancel_all()
        self._executor.shutdown(wait=False, cancel_futures=True)
        with self._lock:
            jobs = list(self._jobs.values())
        futures = [job.future for job in jobs if job.future is not None]
        if wait and futures:
            _, unfinished = wait_futures(futures, timeout=max(0.0, timeout or 0.0))
            remaining = {id(future) for future in unfinished}
            return [job.id for job in jobs if job.future is not None and id(job.future) in remaining]
        return [job.id for job in jobs if job.future is not None and not job.future.done()]
