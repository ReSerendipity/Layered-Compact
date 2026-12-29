# Layered-Compact

[![CI](https://img.shields.io/github/actions/workflow/status/ReSerendipity/Layered-Compact/ci.yml?branch=main)](https://github.com/ReSerendipity/Layered-Compact/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/ReSerendipity/Layered-Compact)](LICENSE)

本地动漫插画**图层拆分 + PSD 导出**工作台。输入一张动漫插画，使用 See-Through（LayerDiff 3D + Marigold）拆成语义 RGBA 图层，在浏览器里编辑图层，并导出可 reopen 验证的 PNG/PSD。

> 当前状态：**`MODEL_TESTED`（真实 See-Through，本机 512 / `--group_offload`）**
>
> 2026-11-25 已用真实 LayerDiff 3D + Marigold 微调权重跑通官方 `inference_psd.py`，导出并 reopen 验证了 16 层 PSD，峰值显存 10.4GB（RTX 5070 Ti Laptop 12GB）。范围仅限 512 分辨率、单张官方示例图；CLI 与 Web 工作台真实任务链路均在该档闭环，1024/1280 分辨率与 TBLR 细分仍未回归。应用内 `/api/health` 的 `mode` 字段仍为 `CODE_READY_MODEL_UNTESTED`（权重不随仓库分发，运行时状态由预检决定）。界面里的 `DEMO` 仍是程序化合成示例，不代表真实拆层结果。可选能力（TBLR / SAM / NF4 / block swap）的预检状态见 §4.1，均未做真实回归。

> 治理规范：[ReSerendipity/.github/governance](https://github.com/ReSerendipity/.github/tree/main/governance)
> 公开契约：[docs/agent-contract.md](docs/agent-contract.md) · 发版档案：[docs/RELEASE_PROFILE.md](docs/RELEASE_PROFILE.md)

## 1. 产品边界

**做**：单张 PNG/JPEG 动漫插画 → 语义图层 → 显示/隐藏、改名、排序、透明预览、单层 PNG → 合成 PNG/PSD。

**不做**：通用文生图、指令编辑、超分、批量视频、通用照片分层、云端多用户服务。

本项目的 PSD 是真正的分层 PSD（psd-tools 写入并以 `PSDImage.open` 重新读取断言），不是“PNG 打包成 zip 改后缀”。

## 2. 功能

- 本地 Web 工作台，默认只监听 `127.0.0.1`。
- 导入 PNG/JPEG；显示原图、可选参考图、当前模型状态。
- See-Through 按需预检；无官方仓库或权重时明确 `NOT_READY`，加载/推理请求返回 `MODEL_NOT_READY`，不静默假成功。
- `/api/models` 为 TBLR、SAM、NF4、block swap 四类可选能力单独给出 `state`/`reason`/`missing`；可选缺失不会把核心 See-Through 误报为未就绪，也不会被当作可用。请求了未就绪的可选能力（TBLR 或缺 LaMa、NF4 缺 bitsandbytes/预量化权重等）时，`POST /api/jobs` 直接返回 409 `OPTIONAL_CAPABILITY_UNAVAILABLE`，不进入必然失败的长时间推理。
- 图层列表：显示/隐藏、重命名、上下排序、按深度重排、透明棋盘格预览、单层 PNG 下载。
- 合成 PNG；PSD 导出后自动 reopen，做画布、层数、名称、bbox、可见性、alpha、透明像素、合成采样共 10 项断言。
- 参数面板（分辨率、步数、seed、低显存档、深度分辨率、TBLR 拆分、超时）、任务进度、取消、超时、显存/进程释放接口。
- DEMO 模式：7 个程序化图层，全部 `DEMO_` 前缀 + 画面水印 + `X-Layered-Demo: true` 响应头，不冒充真实拆层。
- 任务队列单 worker 串行执行；真实引擎另用跨进程锁与拿锁后的显存门禁，避免多个 CLI/API 进程同时抢占 GPU。
- CLI 已有串行 `batch`；方案 A 在现有执行路径上增加持久 JSON 批量清单、有界重试、断点续跑与跨进程引擎锁。

**工作台实拍（2026-12-14，真实运行界面；输入为程序化合成插画）**

![DEMO 拆层：合成预览（含 DEMO ONLY 水印）与 7 个 DEMO_ 前缀图层](docs/assets/readme-layered-compact-01-demo-layers-20261214.png)

![PSD 导出 reopen 验证表：画布/层数/名称/bbox/可见性/alpha/合成采样等 10 项断言全 PASS](docs/assets/readme-layered-compact-02-psd-verify-20261214.png)

![真实拆层进行中：512 档 + group_offload，阶段「layerdiff · LayerDiff 3D 拆层中」](docs/assets/readme-layered-compact-03-real-running-20261214.png)

![真实拆层完成态：512×512 合成预览与 8 个真实命名图层（无 DEMO 标记）](docs/assets/readme-layered-compact-04-real-result-20261214.png)

*图注：上两张为 DEMO 模式（程序化合成，非模型结果）：DEMO 预览带 `DEMO ONLY` 水印、7 个 `DEMO_` 图层；其 PSD 导出后自动 reopen，10 项结构断言全部 PASS。下两张为 2026-12-14 在本机以默认 **512 档 + group_offload** 真实运行 See-Through（LayerDiff 3D + Marigold）的结果：进行中截图显示阶段进度；完成后得到 8 个真实命名图层（headwear/tail/back hair/irides/eyelash/face/topwear/legwear），无 DEMO 标记。示例输入为程序化合成插画；画面不含本机路径等可识别元素。*

## 3. 快速开始（无需权重）

前置：Windows + Python 3.12（本项目在 `C:\Python312\python.exe` 下验证）。

```powershell
cd <仓库根>
C:\Python312\python.exe -m venv .venv
.venv\Scripts\python.exe -m pip install -U pip
.venv\Scripts\pip.exe install -r requirements.txt
.\run_dev.cmd
```

打开 http://127.0.0.1:8765/ 。`run_dev.cmd` 只绑定 `127.0.0.1:8765`，不对外网开放。

最小操作：

1. 拖入一张 PNG/JPEG（可选再拖一张参考图；参考图仅视觉对照，不参与推理）。
2. 点 **运行 DEMO 拆层**，等待任务变成 `SUCCEEDED`。
3. 在图层区改名/显隐/排序，点单层或合成预览。
4. 点 **合成 PNG** 或 **分层 PSD**；PSD 会显示 reopen 验证表。

命令行冒烟（会自己启动并关闭 uvicorn）：

```powershell
.venv\Scripts\python.exe scripts\dev_smoke.py
```

## 4. 真实 See-Through（本机 512 已实测）

真实模型不随仓库分发，也不在安装时下载。你需要：

1. 克隆官方仓库到 `external/see-through`。
2. 在**独立环境**安装官方依赖（torch 2.8 + cu128、diffusers 0.37 等），不要把 torch 装进本项目轻量 `.venv`。
3. 下载 LayerDiff 3D 与 Marigold 微调权重到 `models/seethrough/...`。
4. 设置 `LAYERED_SEETHROUGH_HOME`、`LAYERED_SEETHROUGH_PYTHON`、`LAYERED_LAYERDIFF_PATH`、`LAYERED_MARIGOLD_PATH`（默认值见 `docs/MODELS.md`）。
5. 启动服务，点 **预检并加载**，状态变 `READY` 后运行真实拆层。

适配层只调用官方 `inference/scripts/inference_psd*.py`，不 vendor、不修改上游代码；`--repo_id_layerdiff` / `--repo_id_depth` 传本地权重路径。

**2026-11-25 本机实测**（RTX 5070 Ti Laptop 12GB，`external/see-through/.venv`，torch 2.11.0+cu128）：

```powershell
external\see-through\.venv\Scripts\python.exe scripts\run_seethrough_real.py `
  --srcp results\real-<ts>\input_test_image.png --save_dir results\real-<ts> `
  --resolution 512 --resolution_depth 768 --steps 30 --seed 42 `
  --layerdiff_dir models\seethrough\layerdiff3d --depth_dir models\seethrough\marigold
```

- 权重：`layerdifforg/seethroughv0.0.2_layerdiff3d`（24 文件，9.462 GiB）+ `24yearsold/seethroughv0.0.1_marigold`（16 文件，3.051 GiB），`HF_ENDPOINT=https://hf-mirror.com` 分段续传，全部对 HF LFS SHA256 逐个校验通过；未下载 SAM、Qwen-Image-Layered。
- 结果：exit 0；总耗时 340.3s（LayerDiff 307.0s + Marigold 32.0s + PSD 1.3s）；`torch` 峰值分配 9868 MiB / 保留 10216 MiB，`nvidia-smi` 采样峰值 10400 MiB。
- 产物：16 层 RGBA PSD + 16 层深度 PSD；psd-tools reopen 断言（画布 512×512、层数、名称、bbox、可见性、alpha、透明像素、深度降序）全过；PSD 合成与输入图 MAE 2.42/255。
- **未测**：1280/1024 分辨率、TBLR 左右拆分（hair 细分走 LaMa，未下载该权重）、SAM body parsing、NF4 / block swap 路径。

明细与哈希见 `reports/layered/phase-c.md`。可选能力的当前预检结论见 §4.1。

### 4.1 可选能力矩阵（本机 2026-11-25 预检）

| 能力 | 请求方式 | 当前状态 | 缺什么 | 真实回归 |
|---|---|---|---|---|
| BF16 / group offload | `low_vram_mode` = `bf16` / `group_offload` | 可用（核心 READY） | — | 512 + group_offload 已闭环 |
| 左右细分 TBLR | `tblr_split=true` | 不可用 | LaMa `lama_large_512px.ckpt` 未缓存（`dreMaz/AnimeMangaInpainting`）；上游 `further_extr` 首次会尝试 torch.hub 在线下载 | 否 |
| SAM body parsing | 无 API 开关（仅预检展示） | 不可用 | `models/seethrough/sam_body` 权重缺失；`detectron2`/`mmcv`/`mmdet` 与 `parse_live2d.py` 入口未装 | 否 |
| NF4 8GB | `low_vram_mode=nf4` | 不可用 | 需预量化权重 `24yearsold/seethroughv0.0.2_layerdiff3d_nf4` + `..._marigold_nf4`；官方环境需 `bitsandbytes` | 否 |
| block swap 8GB | `low_vram_mode=blockswap` | 脚本与 bf16 权重就位 | —（脚本内部把 Marigold 仓库硬编码，离线时依赖 HF 缓存） | 否 |

`/api/models` 的 `optional_capabilities` 数组逐项给出上述状态；`state_reason` 只在核心 READY 时追加“可选能力缺失 N 项”，核心 `missing` 不含任何可选项。

## 5. 显存与证据等级

| 档位 | 结论 | 依据 | 等级 |
|---|---|---|---|
| 6 GB | 不承诺 | 官方最低 8GB | 估算 |
| 8 GB | 可跑、慢 | 官方 NF4 / block swap 约 8GB @1280 | 官方声明 |
| 12 GB | 可跑（项目实测） | 本项目 512 / `--group_offload`：峰值 10.4GB、340s 单张；官方 bf16 12–16GB @1280；第三方 5090 reserved 7.31GB、385s | 项目实测（512）+ 官方声明 + 第三方实测 |
| 16 GB | 相对稳、待实机 | 官方 bf16 12–16GB；第三方 @1280 约 16GB 最低 | 官方声明 + 第三方实测 |
| 24 GB | 舒适 | 第三方 @2048 reserved 22.56GB + Marigold 2.59GB | 第三方实测 |

官方 README 未披露测试卡型，因此不标“官方实测”。详细来源、第三方链接和待验证项见 `docs/MODELS.md`。12GB 档仅有 512 / `--group_offload` 项目实测；12GB/1280 与 16GB 的“稳”仍是假设，不是本项目实测结论。

## 6. 目录结构

```text
Layered-Compact/
  app/                     # 业务后端：FastAPI、JobManager、任务/图层/PSD、官方引擎适配
    api.py                 # HTTP 路由、上传、图层编辑、导出
    main.py                # FastAPI 入口，只由 run 脚本绑定 127.0.0.1
    config.py              # 路径、上限、模型清单加载
    errors.py              # 稳定错误码
    models_registry.py     # 预检状态机 NOT_READY/READY
    capabilities.py        # TBLR/SAM/NF4/block swap 可选能力探测（不参与核心门禁）
    adapters/
      seethrough.py        # 子进程调用官方脚本，解析 PSD
      marigold.py          # 只读深度 PSD
    pipeline/
      layers.py            # Layer、alpha 裁剪、合成、DEMO 水印
      demo.py              # 7 层程序化 DEMO 角色
      psd_export.py        # PSD 写入 + reopen 断言
      jobs.py              # 队列、进度、取消、超时、图层编辑
      runner.py            # DEMO / 真实 runner
    static/                # index.html / style.css / app.js
  desktop/                 # Tauri 进程/端口/窗口壳，不承载模型业务
    src/                   # 桌面壳前端与 bridge
    src-tauri/             # Rust/Tauri：PythonProcess、端口、窗口、健康检查、updater
  external/
    see-through/           # 官方推理代码 + 独立重依赖环境（用户自备）
  config/models.yaml       # 模型 URL、许可、体积、环境变量、预设
  docs/MODELS.md           # 代码许可 vs 权重许可
  ARCHITECTURE.md          # 组件、数据流与边界
  docs/VERIFICATION.md     # 测试与冒烟记录
  scripts/dev_smoke.py     # 开发模式冒烟
  tests/                   # pytest；数量以实际收集为准
  models/                  # 数据：用户自行下载的模型权重（git 忽略）
  workspace/               # 数据：运行时上传/任务/产物（git 忽略）
  results/                 # 数据：CLI/真实推理输出；批量清单默认在其 .layered-batch/ 下
  reports/                 # 数据：测试/验收报告产物（git 忽略）
  backups/                 # 历史备份快照（git 忽略）
```

代码职责分三层：`app/` 是业务后端，`desktop/` 是 Tauri 进程、端口与窗口壳，`external/see-through/` 是官方推理代码及其独立重依赖环境。`models/`、`workspace/`、`results/` 及 `--output-dir` 指定目录是权重或运行数据，不是三层代码。
## 7. API 摘要

| 方法/路径 | 用途 |
|---|---|
| `GET /api/health` | 健康检查、模型状态、DEMO 声明 |
| `GET /api/models` | 模型 URL/许可/体积/路径/下载提示 |
| `POST /api/models/{id}/load` | 预检并标记 READY（无权重返回 409） |
| `POST /api/system/unload` | 释放进程内缓存/子进程状态 |
| `POST /api/uploads` | 上传 PNG/JPEG，校验 64–4096px、≤16MP、≤25MB |
| `POST /api/jobs` | 创建 demo/seethrough 任务，返回 202 |
| `GET /api/jobs/{id}` | 状态、进度、阶段、错误、产物 |
| `POST /api/jobs/{id}/cancel` | 取消排队/运行任务 |
| `GET/PATCH /api/jobs/{id}/layers...` | 图层列表、改名/显隐、排序 |
| `GET .../composite.png` | 合成 PNG |
| `GET .../layers/{lid}/png` | 单层 PNG |
| `GET .../depth.png` | 深度预览 |
| `POST .../export` | `{"format":"png"}` 或 `{"format":"psd"}` |
| `GET /api/artifacts/{id}` | 下载产物 |

错误码：`MODEL_NOT_READY`、`OPTIONAL_CAPABILITY_UNAVAILABLE`、`INVALID_IMAGE`、`UNSUPPORTED_IMAGE`、`UPLOAD_TOO_LARGE`、`VALIDATION_ERROR`、`LAYER_NAME_CONFLICT`、`JOB_NOT_EDITABLE`、`PSD_VERIFY_FAILED`、`ENGINE_RUN_FAILED` 等。

## 8. 测试与验证

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe scripts\dev_smoke.py
```

自动化测试数量以 `pytest` 实际收集为准，不在文档中硬编码；本轮批量续跑改动的最终命令、收集数与结果见 `docs/VERIFICATION.md` §11。开发模式冒烟覆盖真实 uvicorn、上传、DEMO 任务、合成 PNG、PSD reopen 与 unload；参数 schema、官方 argv 白名单和可选能力门禁测试继续保持无权重、无真实子进程。

浏览器验收脚本（`--prepare-only` 只验证 NOT_READY 语义；真实阶段按 `--resolution` 选择档位）：

```powershell
# 准备阶段（要求开发/无权重 NOT_READY 环境）
.venv\Scripts\python.exe scripts\browser_real.py --base-url http://127.0.0.1:8875 --prepare-only
# 真实阶段；非 512 档位会先查显存门槛，缺档位直接 exit 2
... scripts\browser_real.py --base-url http://127.0.0.1:8875 --resolution 1024 --timeout 1800
```

真实推理实测（2026-11-25，512 / `--group_offload`）：

```powershell
external\see-through\.venv\Scripts\python.exe scripts\run_seethrough_real.py --srcp results\real-<ts>\input_test_image.png --save_dir results\real-<ts> --resolution 512 --resolution_depth 768 --steps 30 --seed 42 --layerdiff_dir models\seethrough\layerdiff3d --depth_dir models\seethrough\marigold
external\see-through\.venv\Scripts\python.exe scripts\verify_psd_upstream.py --psd results\real-<ts>\input_test_image.psd
```

结果：exit 0；峰值显存 10400 MiB（采样）/ 9868 MiB（`torch` 分配）；PSD 16 层、画布 512×512、9 项 reopen 断言全过。`scripts/run_seethrough_real.py` 只做计时/显存埋点，推理逻辑仍由上游脚本执行。

PSD 验证使用 `psd-tools` 1.27.0 的 `PSDImage.new(mode="RGBA")`，因为 `mode="RGB"` 会在 reopen 时丢失图层 alpha；这是阶段 A 探针发现并已修正的实现细节。PSD 断言只代表 psd-tools 可 reopen，不代表 Adobe Photoshop 像素级一致。

## 9. 许可

- 本项目代码：Apache-2.0，见 `LICENSE`。
- 上游 See-Through 代码：Apache-2.0，不随本项目分发。
- LayerDiff 3D 权重：HF metadata 为 `openrail++`（有模型卡），继承 Animagine XL 4.0 / SDXL 的 **Open RAIL++-M** 与 LayerDiffuse 的 Open RAIL-M；允许商用但受用途限制。
- Marigold 动漫微调：HF metadata 为 `openrail++`（有模型卡），继承 Marigold Depth v1.1 / SD2 的 **Open RAIL++-M**。
- SAM Body Parsing：按基线 Apache-2.0，可选，未下载。
- Qwen-Image-Layered：Apache-2.0，20B，仅比较，不接入。

**权重不入库、不随安装包分发。** 本项目不承诺无条件商用，也不代表上游作者背书。完整清单与链接见 `NOTICE`、`docs/THIRD_PARTY_NOTICES.md`、`docs/MODELS.md`。

## 10. 已知限制

- 真实 See-Through 只在本机 512 / `--group_offload` 验证；1024/1280 未真实回归。非 512 的浏览器验收脚本会按档位检查显存（512→10.5GiB、768→11.5、1024→14、1280→16，后三档为估算/官方上界），不足直接退出 2，不冒充实测通过。
- TBLR 缺 LaMa checkpoint、SAM 缺权重与运行时、NF4 缺预量化权重与 bitsandbytes：这些是可选项，`/api/models` 会如实标注，请求时返回 409，不影响核心 `READY`/`NOT_READY` 判定。
- 6GB 无官方支持路径，不承诺。
- 12GB 仅有 512 / `--group_offload` 项目实测；12GB/1280 与 16GB 仍是上游证据 + 待实机验证。
- 参考图仅视觉对照，不参与条件生成。
- 单任务单图；CLI 已有串行 `batch`，方案 A 新增持久清单、有界重试与断点续跑；不支持并发 GPU 推理、撤销栈、多人协作。
- 真实推理依赖用户自备官方仓库与独立 Python 环境；本项目的 `/api/system/status` 在未安装 torch 时只返回 `torch 未安装`，不伪造 GPU 信息。
- PSD 只保证 psd-tools 可 reopen 和结构断言，不保证与 Photoshop 完全一致。

## 11. CLI（人 / AI agent 可调用）

桌面安装器把 `<InstallDir>` 注册到当前用户 PATH，任意目录可敲 `layered`；源码树直跑用项目 venv：

```powershell
# 数据类（秒级，无需权重）
.venv\Scripts\python.exe app\integrated_app\cli.py models list --json
.venv\Scripts\python.exe app\integrated_app\cli.py system status --json

# 五类动作（DEMO 秒级；--mode seethrough 需自备权重/官方环境）
layered layers run -i photo.png --resolution 512 --json
layered composite export -i photo.png --json
layered depth export -i photo.png --json
layered export run -i photo.png --format psd --json
layered artifacts run -i photo.png --json

# 串行批量：方案 A 持久清单 + 有界重试 + 断点续跑
layered batch run -i photos\ --resume --max-attempts 3 --json
# 可选：显式指定清单路径
layered batch run -i photos\ --resume --max-attempts 3 --state-file state\batch.json --json
```

批量清单默认写入 `<output-dir>/.layered-batch/<batch_id>.json`；未指定 `--output-dir` 时为 `results/.layered-batch/<batch_id>.json`，并更新同目录 `latest.json`。清单读改写受独立跨进程锁保护，同一输出目录不能并发执行两个批次。`--state-file` 可选，用于显式指定清单路径。`--resume` 从持久清单恢复，`--max-attempts 3` 限制瞬态错误的重试次数。恢复时不会仅凭相同 stem 跳过条目，也不会在输入或有效参数变化后复用旧结果；只有产物与 artifact sidecar 的哈希一致时才视为可复用成功。

契约：`--json` 任意位置生效（stdout 只有一行 `Result` 信封，日志走 stderr）；退出码 0 成功 /
1 业务错误 / 2 用法错误 / 3 未就绪；产物落 `results/<job_id>/`。运维子命令：
`model load|unload`、`engines`、`download list`、`serve`、`system status|health|gpu|config`。

复用常驻服务：`--server http://127.0.0.1:<port>` 或环境变量 `LAYERED_CLI_SERVER`，
否则自动读项目根 `.server_port`（桌面壳启动时写入）；`--no-remote` 强制直调。
HTTP 路径只省服务启动、提供 `jobs list/show/cancel` 跨命令共享，**不省每任务 9.5GB/3.1GB 权重加载**（既有常驻服务方案）。

可选能力缺失时 CLI 在 0 秒拦截、退出码 3 + `OPTIONAL_CAPABILITY_UNAVAILABLE` + 安装指引
（TBLR 缺 LaMa、NF4 缺 bitsandbytes/预量化权重、SAM 无请求开关仅预检）；
`--no-tblr` 可绕过 TBLR。Qwen-Image-Layered 仅对比，不接入。
详见 `docs/ADR-CLI.md`、`reports/cli-real-512-smoke.md`。

## 12. 更新路线

单一完整资产集路线：官网下载与客户端「检查更新」给同一套
`Layered-Compact-Setup-v<version>.exe` + `Layered-Compact-Data.7z.001..NNN` + `SHA256SUMS`。
自更新链路：解析唯一 Setup、卷号连续的全部分卷与清单 → 下载到同一版本目录并逐文件校验 SHA256 →
应用有序退出 → NSIS `/S` 静默安装 → 安装器按 `/RELAUNCH` 自动重启应用（第 7 步）。
缺 Setup、缺 `.001`、卷号断号、缺 `SHA256SUMS` 或任一哈希不符都明确失败、不启动安装器，
绝不回退增量 zip 或任意 exe。权重走应用内下载管理器，不随包分发，不引入差分/增量双路线。
验收 workflow 见 `.github/workflows/verify-relaunch.yml`（发版后手动触发，下载完整资产集并实装验收）。

## 发布与更新（FAM-07/08/09）

- FAM-07：Release 必须同时提供 `SHA256SUMS` 与 `SHA256SUMS.sig`（SSH Ed25519，签名者 `family-release-2026`，命名空间 `family-release`）。更新器先验签清单，再逐个校验安装包与分卷的 SHA256；缺签名或校验失败直接拒绝安装。发布时执行 `scripts/release/sign_release.ps1`。
- FAM-08：安装阶段由 `family_update.ps1` 助手先备份 `app/`，等待 NSIS 安装结果并轮询 `http://127.0.0.1:{port}/api/health`；失败时恢复备份并重启旧版本。NSIS 在缺卷、解压失败、壳缺失等 Abort 前写入失败结果。
- FAM-09：内置 `family_licensing.py`，提供 `/license`、`/api/license/status|accept|history`；首次使用需接受 EULA，接受记录持久化到 `data/licenses`。

## 分辨率与显存（LAY-03/07）

- **512 是唯一承诺档**：默认按 512 长边运行，8GB 显存可完成拆层与 PSD 导出。
- **1024/1280 标注 experimental**：需要更大显存，当前仓库没有可复现的真实回归数据；在拿到实测“分辨率-显存-耗时”表之前，UI 与 Release 说明都只能标实验性，不能承诺可用。
- 新机安装：`pwsh scripts/install_runtime.ps1`；只做预检加 `-CheckOnly`，同时检查显存加 `-Vram`。
- 运行时锁：`runtimes/see-through/runtime.json` 的 `upstream.commit` 固定 See-Through 源码版本，`requirements.lock` 固定 Python 直接依赖；预检会拒绝 HEAD 不一致或显存不足的机器。

## English

Layered-Compact is a local layer-separation and PSD-export workbench for anime illustrations. It runs See-Through (LayerDiff 3D + Marigold) to split an image into semantic RGBA layers, lets you edit them in the browser, and exports PNG or a layered PSD that is re-opened and verified programmatically. The service binds 127.0.0.1 only. Start it with `.\run_dev.cmd` (http://127.0.0.1:8765); the CLI entry point is `app\integrated_app\cli.py`. The model code and multi-gigabyte weights are user-supplied: clone the official See-Through repository into `external/see-through`, install its dependencies in a separate environment, and place the LayerDiff 3D and Marigold checkpoints under `models/seethrough/`. Without those assets the app stays NOT_READY, and DEMO mode is clearly labeled as synthetic.

![Real 512px layer separation result: composite preview and 8 named layers](docs/assets/readme-layered-compact-04-real-result-20261214.png)

*Caption: a real See-Through run at the default 512px tier with group offload on 2026-12-14 — the composite preview renders the model output, and the layer list shows 8 genuinely named layers (no DEMO markers). Input was a programmatically generated synthetic illustration; screenshot taken from the running local server.*
