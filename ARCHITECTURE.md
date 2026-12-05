# 架构 — Layered-Compact

> 台账：`delivery=tool`、`lifecycle=active`（`governance/desired-state.json`）。

## 1. 定位

本地动漫插画拆层与 PSD 导出工作台：输入 PNG/JPEG，经用户自备的 See-Through（LayerDiff 3D + Marigold）上游环境生成 RGBA 图层，在浏览器编辑、预览并导出 PNG/PSD。`DEMO` 只是程序化七层 fixture，不是模型结果；本仓不做通用照片分层、文生图或云端多用户服务。

## 2. 组件与依赖方向

```text
desktop/src-tauri → scripts/desktop_launch.py
  → app/main.py + app/api.py
  → app/pipeline/jobs.py、runner.py、batch_store.py
  ├─ demo.py → layers.py / psd_export.py
  └─ app/adapters/seethrough.py → external/see-through 独立 Python 环境
                                  → 官方 inference/scripts/inference_psd*.py
```

| 组件 | 目录/入口 | 职责 | 入库 |
|---|---|---|---|
| Web 业务层 | `app/api.py`、`app/main.py`、`app/config.py` | 路由、上传、错误映射、静态页和路径/环境配置 | 是 |
| 任务与图层 | `app/pipeline/` | FIFO 队列、取消/超时、批量清单、图层编辑、DEMO、PSD 写入与 reopen 校验 | 是 |
| 模型适配 | `app/adapters/`、`app/models_registry.py`、`app/capabilities.py` | 官方 argv、进度/终止、PSD 解析、核心与可选能力预检 | 是 |
| CLI | `app/integrated_app/cli.py` | 单任务、串行批量、恢复、服务复用和稳定 JSON 输出 | 是 |
| 桌面壳 | `desktop/` | Tauri 窗口、端口、Python 进程与更新，不实现推理 | 是 |
| 上游与数据 | `external/see-through/`、`models/`、`workspace/`、`results/` | 用户自备推理代码/重依赖、权重、任务和导出 | 否 |

依赖只能由 API/CLI 指向任务与适配器，再由适配器启动上游子进程；上游不导入 `app/`，应用轻量 `.venv` 不安装 torch。`config/models.yaml` 是只读清单，任务状态写入 `workspace/`，CLI 批量状态写入输出侧清单。

## 3. 数据流

1. **输入**：`app/api.py` 接收 PNG/JPEG，校验格式、64–4096 px、像素和 25 MB 上限；参考图只供视觉对照，不参与推理。
2. **处理**：`jobs.py` 以单 worker 串行执行。DEMO 走 `pipeline/demo.py`；真实任务由 `runner.py`/`adapters/seethrough.py` 获取跨进程 `engine.lock`，在锁内做显存门禁后调用官方脚本，解析输出 PSD 与深度 PSD。取消/超时在阶段边界检查并终止子进程。
3. **输出/持久化**：图层经 `layers.py` 裁剪、排序和合成，`psd_export.py` 写出并重新打开核对画布、层名、bbox、可见性、alpha 与合成采样。API 任务和产物位于 `workspace/jobs|artifacts/<id>/`；CLI 批量使用原子 JSON manifest、稳定 `item_key`、有界重试与 `INTERRUPTED` 恢复，成功复用还要求产物及 sidecar 哈希匹配。

## 4. 外部依赖

| 依赖 | 用途 | 缺失或不可用时的行为 |
|---|---|---|
| FastAPI、Pillow、NumPy、psd-tools | 轻量 Web/图像/PSD 流程 | 缺失则服务或导出不可用；坏输入返回 4xx |
| `external/see-through` 与独立 torch/diffusers 环境 | 真实 LayerDiff/Marigold 推理 | 预检逐项列出缺失，核心 `NOT_READY`；加载/建真实任务返回 409 `MODEL_NOT_READY`，不伪造图层 |
| 官方权重与可选 LaMa/SAM/NF4/block-swap 组件 | 核心拆层及可选细分/低显存路径 | 可选能力单独报告；请求被阻断的可选项返回 409 `OPTIONAL_CAPABILITY_UNAVAILABLE`，不改变核心 READY 口径 |
| NVIDIA 驱动/GPU 与 `nvidia-smi` | 真实推理和显存检查 | 子进程失败转为 `ENGINE_RUN_FAILED`；取消/超时终止进程；未做的分辨率和可选路径不宣称通过 |
| Tauri/NSIS/7za | 桌面打包安装 | 仅影响构建；7za 可由 `-SevenZipStandalone`、`LAYERED_7ZA` 或本仓 `scripts/installer/` 提供 |

## 5. 边界与非目标

- 不 vendored 或修改官方 See-Through 代码，不把上游、torch 环境和数 GB 权重放进应用包。
- 不做通用照片分层、视频超分、指令编辑、云端账户/多用户并发；GPU 执行由应用和 CLI 共用同一把引擎锁。
- 不把 `models/`、`external/`、`workspace/`、`results/`、`backups/`、缓存、虚拟环境和 `local/` 私有文件入库。
- 与 TripoSR-Lite 等兄弟仓不共享模型、GPU 锁或任务目录；各自的 `LAYERED_*` 环境变量只约束本仓。

## 6. 变更影响面

| 改什么 | 必须同步 | 由谁校验 |
|---|---|---|
| 上游脚本、参数或低显存模式 | `app/adapters/seethrough.py`、`app/capabilities.py`、`config/models.yaml`、`docs/MODELS.md`、argv/可选能力测试 | 维护者；真实 GPU 路径另跑验收 |
| 图层、PSD 或深度处理 | `pipeline/layers.py`、`psd_export.py`、`adapters/marigold.py`、README/`docs/VERIFICATION.md` 与 PSD 测试 | 维护者 |
| 任务状态、取消、批量恢复 | `jobs.py`、`runner.py`、`batch_store.py`、CLI/API 与持久清单测试 | 维护者 |
| 模型路径、权重或许可 | `config/models.yaml`、`app/config.py`、`models_registry.py`、`docs/MODELS.md`、`docs/THIRD_PARTY_NOTICES.md` | 维护者 |
| 版本、入口、打包内容 | `app/config.py`、`desktop` 三件套、`scripts/assemble_desktop_staging.ps1`、NSIS、`tests/test_desktop_version.py`/`test_cli_installer.py` | 维护者 |
