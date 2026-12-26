"""In-memory job queue with progress, cancellation, timeout and disk recovery."""
from __future__ import annotations

import json
import logging
import os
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
from app.family_task_store import SQLiteTaskStore, TaskRecord
from app.pipeline.layers import Layer, normalize_layer_name, reorder_layers, sort_layers_by_depth

logger = logging.getLogger("layered.jobs")

TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT"}
STATE_FILE = "job.json"
ACTIVE_STATUSES = {"QUEUED", "RUNNING"}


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

    def _relative(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.work_dir.resolve()).as_posix()
        except (ValueError, OSError):
            return str(path)

    def to_state(self) -> dict:
        """Serializable snapshot used by ``job.json`` (LAY-01)."""
        return {
            "schema_version": 1,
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
            "canvas": [int(self.canvas_size[0]), int(self.canvas_size[1])],
            "params": self.params,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "layers_version": self.layers_version,
            "image_path": str(self.image_path),
            "reference_path": str(self.reference_path) if self.reference_path else None,
            "layers": [
                {
                    "id": layer.id,
                    "name": layer.name,
                    "order": layer.order,
                    "visible": layer.visible,
                    "file": self._relative(layer.path),
                    "left": layer.left,
                    "top": layer.top,
                    "width": layer.width,
                    "height": layer.height,
                    "demo": layer.demo,
                    "depth": layer.depth,
                    "semantic": layer.semantic,
                    "group": layer.group,
                    "meta": layer.meta,
                }
                for layer in self.layers
            ],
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
    def __init__(
        self,
        runner: Callable[[Job, ProgressReporter], None],
        max_workers: int = 1,
        *,
        work_root: Path | None = None,
        restore: bool = True,
        task_store: SQLiteTaskStore | None = None,
    ):
        self._runner = runner
        self._jobs: dict[str, Job] = {}
        self._lock = threading.RLock()
        self._work_root = Path(work_root) if work_root is not None else None
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="layered-job")
        self._task_store = task_store or (
            SQLiteTaskStore(self._work_root / "tasks.sqlite3") if self._work_root is not None else None
        )
        if restore and self._work_root is not None:
            self.restore()

    # ------------------------------------------------------------------ state file
    def persist(self, job: Job) -> None:
        """Best-effort atomic write of ``<work_dir>/job.json``."""
        try:
            with job.lock:
                payload = json.dumps(job.to_state(), ensure_ascii=False, indent=2, default=str)
            tmp = job.work_dir / f".{STATE_FILE}.{uuid.uuid4().hex}.tmp"
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, job.work_dir / STATE_FILE)
        except (OSError, TypeError, ValueError) as exc:  # disk full / bad meta must not kill job
            logger.warning("job state persist failed for %s: %s", job.id, exc)
        self._mirror(job)

    def _mirror(self, job: Job) -> None:
        """FAM-02：把任务状态镜像到统一 TaskStore；失败不阻断图层处理。"""
        if self._task_store is None:
            return
        status = {
            "QUEUED": "pending",
            "RUNNING": "running",
            "SUCCEEDED": "done",
            "FAILED": "failed",
            "CANCELLED": "cancelled",
            "TIMEOUT": "failed",
        }.get(str(job.status).upper(), "failed")
        error = job.error if isinstance(job.error, dict) else None
        try:
            self._task_store.upsert(
                TaskRecord(
                    task_id=job.id,
                    kind="layered",
                    status=status,
                    stage=job.stage,
                    message=job.message or (str(error.get("message", "")) if error else ""),
                    progress=float(job.progress or 0) / 100.0,
                    created_at=job.created_at,
                    started_at=job.started_at,
                    finished_at=job.finished_at,
                    error_code=str(error.get("code", "")) if error else "",
                    error_detail=error,
                    artifacts=list(job.artifacts or []),
                    params=dict(job.params or {}),
                    meta={"mode": job.mode, "engine": job.engine, "demo": job.demo},
                )
            )
        except Exception as exc:  # noqa: BLE001 - index is best effort
            logger.warning("task mirror failed for %s: %s", job.id, exc)

    def restore(self) -> int:
        """Load persisted jobs under ``work_root``; mark interrupted work as failed."""
        restored = 0
        if self._work_root is None or not self._work_root.is_dir():
            return restored
        for state_path in sorted(self._work_root.glob(f"*/{STATE_FILE}")):
            job = self._load_state(state_path)
            if job is None:
                continue
            with self._lock:
                self._jobs[job.id] = job
            self._mirror(job)
            restored += 1
        if restored:
            logger.info("restored %d persisted Layered jobs", restored)
        return restored

    def _load_state(self, state_path: Path) -> Job | None:
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("schema_version") != 1:
                raise ValueError("unsupported schema")
            work_dir = state_path.parent.resolve()
            root = self._work_root.resolve() if self._work_root else work_dir.parent
            if work_dir.parent != root:
                raise ValueError("state file outside job root")
            canvas = data.get("canvas") or [0, 0]
            if not isinstance(canvas, list) or len(canvas) != 2:
                raise ValueError("invalid canvas")
            layers: list[Layer] = []
            for raw in data.get("layers") or []:
                if not isinstance(raw, dict):
                    continue
                path = (work_dir / str(raw.get("file", ""))).resolve()
                if work_dir not in path.parents and path != work_dir:
                    logger.warning("skip layer outside job dir: %s", path)
                    continue
                if not path.is_file():
                    logger.warning("skip missing layer file: %s", path)
                    continue
                layers.append(
                    Layer(
                        id=str(raw.get("id")),
                        name=str(raw.get("name")),
                        order=int(raw.get("order", 0)),
                        visible=bool(raw.get("visible", True)),
                        path=path,
                        left=int(raw.get("left", 0)),
                        top=int(raw.get("top", 0)),
                        width=int(raw.get("width", 1)),
                        height=int(raw.get("height", 1)),
                        demo=bool(raw.get("demo", False)),
                        depth=raw.get("depth"),
                        semantic=raw.get("semantic"),
                        group=raw.get("group"),
                        meta=raw.get("meta") or {},
                    )
                )
            status = str(data.get("status") or "FAILED")
            error = data.get("error")
            message = str(data.get("message") or "")
            finished_at = data.get("finished_at")
            if status in ACTIVE_STATUSES:
                status = "FAILED"
                error = {"code": "JOB_INTERRUPTED", "message": "服务重启，任务已中断"}
                message = "服务重启，任务已中断"
                finished_at = utc_now()
            if data.get("layers") and not layers:
                status = "FAILED"
                error = {"code": "JOB_ARTIFACTS_MISSING", "message": "图层文件缺失，无法恢复"}
                message = "图层文件缺失，无法恢复"
                finished_at = utc_now()
            job = Job(
                id=str(data.get("job_id") or work_dir.name),
                mode=str(data.get("mode") or "demo"),
                status=status,
                progress=int(data.get("progress", 0)),
                stage=str(data.get("stage") or "done"),
                message=message,
                image_path=Path(str(data.get("image_path") or work_dir / "missing.png")),
                reference_path=Path(data["reference_path"]) if data.get("reference_path") else None,
                canvas_size=(int(canvas[0]), int(canvas[1])),
                work_dir=work_dir,
                params=data.get("params") or {},
                created_at=str(data.get("created_at") or utc_now()),
                started_at=data.get("started_at"),
                finished_at=finished_at,
                error=error,
                layers=layers,
                artifacts=[],
                demo=bool(data.get("demo", False)),
                engine=str(data.get("engine") or "NONE"),
                note=data.get("note"),
                layers_version=int(data.get("layers_version", 0)),
            )
            if status != data.get("status"):
                self.persist(job)
            return job
        except (OSError, ValueError, TypeError, KeyError) as exc:
            logger.warning("skip unreadable job state %s: %s", state_path, exc)
            return None

    # ------------------------------------------------------------------ lifecycle
    def submit(
        self,
        *,
        mode: str,
        image_path: Path,
        reference_path: Path | None,
        canvas_size: tuple[int, int],
        work_root: Path | None = None,
        params: dict,
    ) -> Job:
        root = Path(work_root) if work_root is not None else self._work_root
        if root is None:
            raise ValidationError("未配置任务工作目录")
        job_id = uuid.uuid4().hex[:12]
        work_dir = root / job_id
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
        self.persist(job)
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

    def list_page(
        self,
        offset: int = 0,
        limit: int = 50,
        *,
        status: str | None = None,
        query: str | None = None,
    ) -> dict:
        """FAM-02：统一任务分页视图，数据来自 SQLite 镜像。"""
        if self._task_store is not None:
            return self._task_store.list_page(offset, limit, status=status, kind="layered", query=query)
        jobs = self.list_jobs()
        if status:
            jobs = [job for job in jobs if str(job.get("status", "")).lower() == status.lower()]
        total = len(jobs)
        page = jobs[max(0, offset) : max(0, offset) + max(1, min(limit, 500))]
        return {"items": page, "total": total, "offset": max(0, offset), "limit": max(1, min(limit, 500))}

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
            self.persist(job)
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
                self.persist(job)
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
        self.persist(job)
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
        self.persist(job)

    def _finish_error(self, job: Job, code: str, message: str, details=None) -> None:
        with job.lock:
            job.status = "FAILED"
            job.stage = "failed"
            job.message = message
            job.error = {"code": code, "message": message}
            if details is not None:
                job.error["details"] = details
            job.finished_at = utc_now()
        self.persist(job)

    def require_success(self, job_id: str) -> Job:
        job = self.get(job_id)
        with job.lock:
            if job.status != "SUCCEEDED" or not job.layers:
                raise JobNotEditable(f"任务尚未成功完成，当前状态: {job.status}")
            return job

    def patch_layer(self, job_id: str, layer_id: str, *, name: str | None, visible: bool | None, group: str | None = None) -> Layer:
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
            if group is not None:
                cleaned = " ".join(str(group).strip().split())
                if len(cleaned) > 64 or any(ch in cleaned for ch in ("/", "\\", "\x00")):
                    raise ValidationError("图层组名不合法")
                layer.group = cleaned or None
            job.layers_version += 1
        self.persist(job)
        return layer

    def reorder(self, job_id: str, ids: list[str]) -> list[Layer]:
        job = self.require_success(job_id)
        with job.lock:
            job.layers = reorder_layers(job.layers, ids)
            job.layers_version += 1
            layers = list(job.layers)
        self.persist(job)
        return layers

    def sort_by_depth(self, job_id: str) -> list[Layer]:
        job = self.require_success(job_id)
        with job.lock:
            if not any(layer.depth is not None for layer in job.layers):
                raise ValidationError("当前任务没有深度数据")
            job.layers = sort_layers_by_depth(job.layers)
            job.layers_version += 1
            layers = list(job.layers)
        self.persist(job)
        return layers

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
            pending = [job.id for job in jobs if job.future is not None and id(job.future) in remaining]
        else:
            pending = [job.id for job in jobs if job.future is not None and not job.future.done()]
        for job in jobs:
            self.persist(job)
        return pending
