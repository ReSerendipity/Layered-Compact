# 模型、许可与显存说明

本文件区分**项目代码许可**、**上游推理代码许可**和**每个模型权重许可**。项目代码是 Apache-2.0；模型权重不入库、不随安装包分发，必须由用户单独下载并遵守上游许可。

- 核查/记录日期：2026-11-24（UTC+8）；权重下载与真实推理：2026-11-25（UTC+8）
- 项目状态：`MODEL_TESTED`（真实 See-Through，512 / `--group_offload`，CLI 路径）
- 2026-11-25 已下载并逐文件校验两个 See-Through 权重仓库（LayerDiff 3D 9.462 GiB + Marigold 3.051 GiB），在本机 RTX 5070 Ti Laptop 12GB 跑通官方 `inference_psd.py`（峰值 10.4GB、340s、16 层 PSD）。证据见 `docs/VERIFICATION.md` §8 与 `reports/layered/phase-c.md`。

## 1. 一览表

| 模型 | 角色 | 上游代码 / 许可 | 权重仓库 / 许可 | 体积 | 首版是否接入 |
|---|---|---|---|---|---|
| See-Through（LayerDiff 3D + Marigold） | 动漫插画拆层主路径 | https://github.com/shitagaki-lab/see-through · Apache-2.0 | `layerdifforg/seethroughv0.0.2_layerdiff3d` + `24yearsold/seethroughv0.0.1_marigold` · Open RAIL++-M | 约 12.6 GB（9.5 + 3.1） | 是（子进程调用官方脚本） |
| NF4 预量化权重（可选） | 8GB 档 NF4 路径 | 同 See-Through | `24yearsold/seethroughv0.0.2_layerdiff3d_nf4` + `24yearsold/seethroughv0.0.1_marigold_nf4` · Open RAIL++-M（继承同上） | 未下载，未称重 | 否（仅预检；bf16 权重不能替代） |
| LaMa inpainting（TBLR 依赖，可选） | 头发/手/耳/眼左右拆分修补 | 上游 `annotators/lama_inpainter` | `dreMaz/AnimeMangaInpainting` 的 `lama_large_512px.ckpt` · 许可以 HF 模型卡为准（本项目未核对） | 约 0.2 GB | 否（仅预检；首次运行由 torch.hub 下载） |
| SAM Body Parsing | 可选身体部位解析 | 上游为 See-Through 可选 annotator | `24yearsold/l2d_sam_iter2` · Apache-2.0（用户基线） | 约 1.3 GB | 否（预检清单保留） |
| Marigold anime fine-tune | 深度预览/排序辅助 | https://github.com/prs-eth/Marigold · Apache-2.0 | `24yearsold/seethroughv0.0.1_marigold` · Open RAIL++-M | 约 3.1 GB | 只读深度 PSD，不单独推理 |
| Qwen-Image-Layered | 仅能力比较 | https://huggingface.co/Qwen/Qwen-Image-Layered · Apache-2.0 | 同仓库 · Apache-2.0 | 约 53.7 GB / 20B | 否（不接入 6–16GB 首版） |
| DEMO | 程序化合成演示 | 本项目代码 · Apache-2.0 | 无需权重 | 0 | 是（强制 `DEMO_`/水印） |

核心权重约 **12.6 GB**；加上可选 SAM 约 **13.9 GB**。这是下载体积口径，不是显存峰值。

## 2. 许可证据与保留项

### 2.1 See-Through 代码

- URL：https://github.com/shitagaki-lab/see-through
- 许可：Apache-2.0（仓库 `LICENSE`）。
- 本项目**不 vendor** 上游代码；运行时由 `app/adapters/seethrough.py` 调用用户克隆目录中的官方 `inference/scripts/inference_psd*.py`。
- 论文：https://arxiv.org/abs/2602.03749（SIGGRAPH 2026）。

### 2.2 LayerDiff 3D 权重

- URL：https://huggingface.co/layerdifforg/seethroughv0.0.2_layerdiff3d
- HF metadata 为 `openrail++`，且**有模型卡**。
- 继承链条：Animagine XL 4.0 / SDXL 的 Open RAIL++-M，以及 LayerDiffuse 的 Open RAIL-M。
- 本项目按 **Open RAIL++-M** 声明：允许商用，但受用途限制（Attachment A）；不承诺无条件商用。
- 体积：约 9.5 GB（第三方下载实测口径）；全景文档另有 7.9 GB 口径。两者不冲突，均为下载体积估算。

### 2.3 Marigold 动漫微调权重

- URL：https://huggingface.co/24yearsold/seethroughv0.0.1_marigold
- HF metadata 为 `openrail++`，且**有模型卡**。
- 继承链条：Marigold Depth v1.1 / SD2 的 Open RAIL++-M。
- 因此本项目按 Open RAIL++-M 声明，体积约 3.1 GB。

### 2.4 SAM Body Parsing

- URL：https://huggingface.co/24yearsold/l2d_sam_iter2
- 按用户许可基线记录为 Apache-2.0，体积约 1.3 GB，可选。
- 首版**不安装 detectron2/mmcv/mmdet**，也不下载该权重；它只出现在预检清单里。

### 2.5 Qwen-Image-Layered（仅比较）

- URL：https://huggingface.co/Qwen/Qwen-Image-Layered
- Apache-2.0，20B，约 53.7 GB。
- 仅作为能力对比项记录，不进入首版运行路径；不能为了“通用”把首版拖到 48GB 级。

## 3. 显存矩阵与证据等级

| 档位 | 结论 | 依据 | 证据等级 |
|---|---|---|---|
| 6 GB | **不可行/不承诺** | 官方最低支持 8 GB；6 GB 需降分辨率且未验证 | 估算 |
| 8 GB | 可跑，慢 | 官方 README：NF4 量化或 block swap bf16 约 8 GB 峰值 @1280 | 官方声明 |
| 12 GB | 本项目仅在 512 / `--group_offload` 实测可跑；1280 未验证 | 本项目 512 实测峰值 10.4 GB、340 s；官方 README：默认 bf16 12–16 GB、`--group_offload` 峰值约 10 GB；第三方 RTX 5090 group_offload reserved 7.31 GB、385 s | 项目实测（仅 512 / group_offload）+ 官方声明 + 第三方实测 |
| 16 GB | 相对稳，待实机 | 官方默认 bf16 12–16 GB；第三方 @1280 不开 offload 最低约 16 GB（LayerDiff reserved 13.69 GB + Marigold 2.49 GB） | 官方声明 + 第三方实测；“16GB 稳”仍需实机验证 |
| 24 GB | 舒适 | 第三方：@2048 LayerDiff reserved 22.56 GB、Marigold 2.59 GB，最低约 24 GB | 第三方实测 |

说明：

- 官方 README 没有披露测试卡型，因此不把官方数值标成“官方实测”，只标“官方声明”。
- 第三方实测来自 ComfyUI-See-through 的 RTX 5090 benchmark：https://github.com/jtydhr88/ComfyUI-See-through ，以及 https://lilting.ch/en/articles/see-through-anime-layer-decomposition 。
- **本项目唯一的真实 GPU 证据是 2026-11-25 的 512 / `--group_offload` 运行**：RTX 5070 Ti Laptop 12GB，峰值 10.4 GB，16 层 PSD；不能外推为 1280 通过。
- **1280、NF4 与 block swap 均未在本项目真实验证**；表中对应档位只能视为官方声明或第三方证据。1024/768 也未做真实回归。
- 16 GB 的“相对稳”仍是待实机验证假设，不是承诺。

## 4. 下载与目录布局（用户自行执行）

> 本轮未执行以下下载命令。权重体积大，请先确认磁盘、显存和上游许可。

### 4.1 官方代码

```powershell
cd C:\Users\Doro\APP\repository\Layered-Compact
git clone https://github.com/shitagaki-lab/see-through external/see-through
```

Windows 下官方 README 的 `ln -sf` 不可用。若脚本需要 `assets` 链接，可在官方仓库内用 junction：

```powershell
New-Item -ItemType Junction -Path external\see-through\inference\assets -Target external\see-through\assets
```

具体相对路径以官方仓库实际结构为准；本项目不复制、不改写上游资产。

### 4.2 权重

```powershell
# 需要先安装 huggingface_hub 并登录（如上游要求）
hf download layerdifforg/seethroughv0.0.2_layerdiff3d --local-dir models/seethrough/layerdiff3d
hf download 24yearsold/seethroughv0.0.1_marigold --local-dir models/seethrough/marigold
# 可选：NF4 预量化权重（8GB 路径，bf16 权重不能替代）
hf download 24yearsold/seethroughv0.0.2_layerdiff3d_nf4 --local-dir models/seethrough/layerdiff3d_nf4
hf download 24yearsold/seethroughv0.0.1_marigold_nf4 --local-dir models/seethrough/marigold_nf4
# 可选：SAM 权重
hf download 24yearsold/l2d_sam_iter2 --local-dir models/seethrough/sam_body
# 可选：TBLR 的 LaMa checkpoint 由官方代码 torch.hub 首次运行下载；也可手动放置
# https://huggingface.co/dreMaz/AnimeMangaInpainting/resolve/main/lama_large_512px.ckpt
# 到 %TORCH_HOME%/hub/checkpoints/，或设置 LAYERED_LAMA_CKPT 指向该文件
```

旧版 CLI 可把 `hf download` 换成 `huggingface-cli download`。下载后每个目录应至少包含 `model_index.json`（SAM 可选目录不强制该 marker）。

### 4.3 独立推理环境

官方管线依赖 PyTorch 2.8 + CUDA 128、diffusers 0.37、transformers 5.0 等，**不要装进本项目的轻量 `.venv`**。建议在官方仓库内另建环境，然后：

```powershell
$env:LAYERED_SEETHROUGH_PYTHON = "C:\path\to\see-through\.venv\Scripts\python.exe"
```

本项目只通过子进程调用这个解释器，不向项目 `.venv` 安装 torch。

官方脚本以 `utils.*` 引用 `common/` 下的模块；适配器会为子进程注入 `PYTHONPATH=<repo>/common`，因此不依赖该环境里 `live2d_common` 的 editable 安装。每次任务的官方脚本 stdout 会写入任务目录的 `engine_out/engine.log`。

### 4.4 依赖与资产边界

| 层 | 依赖来源 | 职责 |
|---|---|---|
| 项目后端 | 根目录 `requirements.txt` 与项目 `.venv` | FastAPI、图像/PSD、测试等轻量依赖；不安装 torch、diffusers 或 transformers |
| 官方推理 | `external/see-through/` 内的 requirements 与独立 `.venv` | PyTorch/CUDA、diffusers、transformers、bitsandbytes 等重依赖，只供官方推理脚本使用 |
| 桌面壳 | `desktop/package.json`、`desktop/src-tauri/Cargo.toml` 及对应 lockfile | Tauri/Rust 与桌面前端构建依赖；不并入任一 Python 环境 |

`external/see-through/` 官方代码和 `models/` 模型权重应按只读资产管理：不 vendor、不改写上游代码，也不原地修改权重。缓存、日志、上传、任务状态和输出应写入用户可写的 `workspace/`、`results/`、`--output-dir` 指定目录或用户自定义目录。现有 `LAYERED_*` 环境变量路径覆盖继续保留，用于把官方代码、解释器、权重和工作区指向用户指定位置。

## 5. 环境变量

| 变量 | 默认 | 用途 |
|---|---|---|
| `LAYERED_SEETHROUGH_HOME` | `external/see-through` | 官方仓库目录 |
| `LAYERED_SEETHROUGH_PYTHON` | `python` | 运行官方脚本的独立环境解释器 |
| `LAYERED_LAYERDIFF_PATH` | `models/seethrough/layerdiff3d` | LayerDiff 3D 权重目录 |
| `LAYERED_MARIGOLD_PATH` | `models/seethrough/marigold` | Marigold 微调权重目录 |
| `LAYERED_SAM_BODY_PATH` | `models/seethrough/sam_body` | 可选 SAM 权重目录 |
| `LAYERED_NF4_LAYERDIFF_PATH` | `models/seethrough/layerdiff3d_nf4` | 可选 NF4 预量化 LayerDiff 目录 |
| `LAYERED_NF4_MARIGOLD_PATH` | `models/seethrough/marigold_nf4` | 可选 NF4 预量化 Marigold 目录 |
| `LAYERED_LAMA_CKPT` | 未设置 | 可选；显式指定 LaMa `lama_large_512px.ckpt`，不设则查 torch.hub 缓存 |
| `LAYERED_QWEN_LAYERED_PATH` | `models/qwen-image-layered` | 仅比较，不接入 |
| `LAYERED_WORKSPACE` | `workspace` | 上传/任务/产物目录 |
| `LAYERED_ENGINE_LOCK` | Windows `%LOCALAPPDATA%\Layered-Compact\engine.lock`；其他平台 `$XDG_STATE_HOME/layered-compact/engine.lock` 或 `~/.local/state/layered-compact/engine.lock` | 真实推理跨进程锁；默认按用户隔离，不随 workspace 改变 |
| `LAYERED_CONFIG` | `config/models.yaml` | 模型清单 |

## 6. 官方低显存模式

| 模式 | 官方脚本 | 说明 |
|---|---|---|
| `bf16` | `inference/scripts/inference_psd.py` | 默认；12–16 GB 档 |
| `group_offload` | `inference/scripts/inference_psd.py` + `--group_offload` | 12 GB 紧档；更慢 |
| `nf4` | `inference/scripts/inference_psd_quantized.py` | 8 GB 档；需预量化权重仓库 + `bitsandbytes`；本机未安装 |
| `blockswap` | `inference/scripts/inference_psd_blockswap.py` | 8 GB 档；更慢 |

三个官方脚本的 argv 并不通用，本项目按模式各自构造（`MODE_COMMANDS`）：

- `inference_psd.py`：`--inference_steps`、`--repo_id_layerdiff`、`--repo_id_depth`、可选 `--group_offload`；
- `inference_psd_quantized.py`：`--num_inference_steps`、`--quant_mode nf4`、`--repo_id_layerdiff/--repo_id_depth`（必须指向 NF4 仓库）；`--group_offload` 上游默认已开，本项目不再额外传；
- `inference_psd_blockswap.py`：`--num_inference_steps`，仅 `--repo_id_layerdiff`；深度仓库在上游脚本内硬编码为 `24yearsold/seethroughv0.0.1_marigold`，不接受本地路径覆盖。

把 bf16 的 `--inference_steps`/`--repo_id_depth` 传给 `nf4`/`blockswap` 会在 argparse 阶段直接失败，因此 `tests/test_resolution_and_capabilities.py` 对每个模式做白名单断言（只构造命令，不启动推理）。

本项目传入 `--repo_id_layerdiff`/`--repo_id_depth` 为本地权重路径，传 `--save_to_psd`、`--tblr_split`、`--resolution`、`--resolution_depth`、`--inference_steps`/`--num_inference_steps`、`--seed` 等官方参数；不伪造模型输出。

## 7. 未测项

- 权重不入库；本机 `models/` 下的 LayerDiff 3D、Marigold 为用户自备，SAM、Qwen、NF4 预量化仓库、LaMa checkpoint 未下载。
- 真实 See-Through 只在本机 512 / `--group_offload` 闭环（CLI 与 Web 工作台各一次）；1280/1024/768 未测。
- 512 档实测：`nvidia-smi` 采样峰值 10,400 MiB，Web 闭环耗时 337 s；1280 与 8/16GB 档峰值未测。
- 未验证 bitsandbytes NF4 在本机 Windows 的可用性（官方环境未安装 `bitsandbytes`，且缺 NF4 预量化权重）。
- TBLR 未回归：缺 LaMa checkpoint；SAM body parsing 未回归：缺权重与 `detectron2/mmcv/mmdet` 运行时。
- block swap 只有命令构造与脚本存在性验证，未跑真实 8GB 推理；该脚本内部硬编码 Marigold 仓库，离线时依赖 HF 缓存。
- 未验证官方脚本全部参数组合；只按三个官方脚本各自的 argparse 构造 argv（见 §6 白名单）。
- PSD 只验证了 psd-tools 1.27.0 的 reopen 结构；未与 Adobe Photoshop 做像素级比对。

## 8. 许可合规提示

Open RAIL++-M 允许商用但附用途限制（Attachment A），例如不得用于违法、伤害、欺诈、歧视、未经同意的深度伪造等。使用前必须阅读完整许可文本；本项目不提供法律意见，也不代表上游作者背书。若你不能接受这些限制，请不要下载或运行对应权重。
