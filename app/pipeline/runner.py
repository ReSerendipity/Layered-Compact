"""Job runner: DEMO composition or real See-Through subprocess."""
from __future__ import annotations

from pathlib import Path

from app.adapters.marigold import MarigoldAdapter
from app.adapters.seethrough import SeeThroughAdapter
from app.errors import ModelNotReady, ValidationError
from app.models_registry import ModelRegistry
from app.pipeline.demo import build_demo_layers
from app.pipeline.jobs import Job, ProgressReporter


class JobRunner:
    def __init__(self, registry: ModelRegistry, seethrough: SeeThroughAdapter, marigold: MarigoldAdapter):
        self.registry = registry
        self.seethrough = seethrough
        self.marigold = marigold

    def __call__(self, job: Job, reporter: ProgressReporter) -> None:
        if job.mode == "demo":
            self._run_demo(job, reporter)
        elif job.mode == "seethrough":
            self._run_seethrough(job, reporter)
        else:
            raise ValidationError(f"未知任务模式: {job.mode}")

    def _run_demo(self, job: Job, reporter: ProgressReporter) -> None:
        reporter.update(5, "validate", "生成程序化 DEMO 图层")
        reporter.sleep(0.15)
        layer_dir = job.work_dir / "layers"
        layers, notice = build_demo_layers(job.canvas_size, layer_dir)
        reporter.update(80, "compose", "DEMO 图层已生成")
        reporter.sleep(0.1)
        job.layers = layers
        job.demo = True
        job.engine = "DEMO"
        job.note = notice
        reporter.update(95, "finalize", "DEMO 任务完成（非真实拆层）")

    def _run_seethrough(self, job: Job, reporter: ProgressReporter) -> None:
        preflight = self.seethrough.preflight()
        if not preflight.get("ready"):
            raise ModelNotReady(
                "See-Through 未就绪：官方仓库或权重缺失",
                details={"missing": preflight.get("missing", [])},
            )
        reporter.update(8, "preflight", "官方仓库与权重预检通过")
        result = self.seethrough.run(
            job.image_path,
            job.work_dir / "engine_out",
            job.work_dir / "layers",
            job.params,
            reporter,
        )
        job.layers = result["layers"]
        job.canvas_size = (int(result["canvas"][0]), int(result["canvas"][1]))
        job.demo = False
        job.engine = "SEE_THROUGH"
        job.note = "官方 See-Through 子进程产出 PSD，已解析为图层；PSD 画布为官方方形分辨率"
        if result.get("depth_psd"):
            try:
                depth_map = self.marigold.read_depth_psd(Path(result["depth_psd"]))
                self.marigold.attach_depth(job.layers, depth_map)
            except ModelNotReady:
                pass
        reporter.update(97, "finalize", "图层解析完成")
        reporter.check()
