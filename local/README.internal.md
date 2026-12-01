# Layered-Compact 对内维护说明

> 本文件为维护者本机说明；对外入口见根 `README.md`。
> 模型、官方仓库、运行态工作区和本机报告不入库。

## 项目定位与真实状态

- 本地动漫插画分层、图层编辑、PNG/PSD 导出工作台；真实引擎为 See-Through。
- 当前真实推理基线：2026-11-25，RTX 5070 Ti Laptop 12 GB，512 分辨率，`--group_offload`。
- 已完成官方模型的真实推理、psd-tools reopen 与浏览器任务链闭环；峰值显存约 10.4 GB。
- 未完成真实回归：1024/1280 分辨率、TBLR、SAM、NF4、block swap。

## 维护入口

- 主进程：`app/main.py`、`app/api.py`。
- 模型状态机：`app/models_registry.py`；可选能力：`app/capabilities.py`。
- See-Through适配：`app/adapters/seethrough.py`。
- 任务、图层、DEMO 与导出：`app/pipeline/`。
- 前端：`app/static/`。
- 模型配置：`config/models.yaml`；模型与许可说明：`docs/MODELS.md`。
- 验证记录：`docs/VERIFICATION.md`、`reports/layered/phase-c.md`。

## 本机环境与资产

- 项目轻量环境：`.venv/`，不要把官方 torch/cu128 环境混入。
- 官方运行时：`external/see-through/.venv/`。
- 官方源码：`external/see-through/`。
- 权重：`models/seethrough/layerdiff3d/`、`models/seethrough/marigold/`。
- 上传、任务与产物：`workspace/`；真实及浏览器证据：`results/`。
- 以上源码/权重/运行目录均按 `.gitignore` 控制，不随仓库分发。

## 必须遵守的口径

- `DEMO` 是程序化合成图层，不是模型生成结果，导出及响应必须保留 DEMO 声明。
- `/api/health` 的状态不能凭界面推断；核心可用性和可选能力是两套判定。
- 可选能力缺失不得把核心 See-Through 降级为未就绪。
- PSD 仅承诺 psd-tools 可 reopen 与结构断言，不承诺 Adobe Photoshop 像素级完全一致。
- 512 实测不能外推为 1024/1280 最低显存或稳定性结论。

## 常用验证

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe scripts\dev_smoke.py
```

改模型参数、低显存模式或可选能力时，除跑 pytest 外，还要核对 `/api/models` 状态、argv 贯通和错误码。真实推理缺权重时验证只应落到 NOT_READY，不能伪造 READY。
