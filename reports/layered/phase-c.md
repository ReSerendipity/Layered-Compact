# Layered-Lite — Phase C：真实 See-Through 拆层（R2）

- 项目：`C:/Users/Doro/APP/repository/Layered-Lite`
- 执行日期：2026-11-25（UTC+8）
- 执行者：豆包（DeepSeek V4.1 Flash，未改模型）
- 结论：**`MODEL_TESTED`**（范围：官方 `inference_psd.py`，512 / `--group_offload`，单张官方示例图，bf16，batch 1）

## 1. 断点续传基线与处置

| 项 | 断点状态 | 本轮处置 |
|---|---|---|
| `external/see-through/` | 已存在，浅克隆（HEAD `fc4440d`） | 未重复克隆 |
| `external/see-through/.venv` | 已存在，Python 3.12.10 + torch 2.11.0+cu128 | 未安装、未升级任何包 |
| `models/seethrough/marigold` | 3.051 GiB | 逐文件校验，全部命中（未重下） |
| `models/seethrough/layerdiff3d` | 约 626 MB 残缺 | 断点续传补齐至 9.462 GiB |

残缺细节：`text_encoder/model.safetensors.chunks/` 的 15 个分块合计 245,095,776 B，比目标 246,144,352 B 少 1,048,576 B（`chunk_000004` 被截断），合并后 SHA256 无法命中，属不可修复残件；已删除该分块目录并按 Range 重下 246 MB（SHA256 命中）。其余大文件（`text_encoder_2` 1.29 GiB、`unet` 7.58 GiB）此前完全缺失。

## 2. 权重：来源、字节数、SHA256

- 下载工具：自建 `r2_fetch.py`（`requests` + HTTP Range，6 并发、64 MB 分段、逐段续传、拼装后整文件 SHA256 复核）
- endpoint：`HF_ENDPOINT=https://hf-mirror.com`，`HF_HUB_DISABLE_XET=1`
- 镜像实测吞吐 28 MB/s（单连接测速 10.9 MB/s），总下载约 9.79 GB / 6 分钟
- 日志：`models/seethrough/download-r2.log`

| 仓库 | 访问/下载日期 | 文件数 | 总字节 | GiB |
|---|---:|---:|---:|---:|
| `layerdifforg/seethroughv0.0.2_layerdiff3d` | 2026-11-25 | 24 | 10,159,649,987 | 9.462 |
| `24yearsold/seethroughv0.0.1_marigold` | 2026-11-25 | 16 | 3,276,274,643 | 3.051 |

大文件 SHA256（本地实算 = Hub LFS oid）：

| 文件 | 字节 | SHA256 |
|---|---:|---|
| layerdiff3d `unet/diffusion_pytorch_model.safetensors` | 8,142,919,672 | `05b5cd5ee2cbd7cd9c23008b7f76918cfc8e75aa0c45e7ce4cd1c741629b8f1d` |
| layerdiff3d `text_encoder/model.safetensors` | 246,144,352 | `e4c36502d1f3fca20e6a8db3af2ab8213bb59178a5ff77aab086f0992cd0237d` |
| layerdiff3d `text_encoder_2/model.safetensors` | 1,389,382,688 | `b361da6fb93514411949c779d3abd7684e19900a6e566eaf64ea5a3697b23a21` |
| layerdiff3d `trans_vae/diffusion_pytorch_model.safetensors` | 210,639,792 | `925ffed4df7b2f57dbb549ac1ef374a26a1ead8d247eaf054dab641f82a8e0b7` |
| layerdiff3d `vae/diffusion_pytorch_model.safetensors` | 167,335,590 | `ce4b137acad050c9072769cfb02fdc6ecb8dc0957586db5f6fab71d18103ccc1` |
| marigold `unet/diffusion_pytorch_model.safetensors` | 2,426,482,432 | `baf19abcc3b59af0e9a32b19781bf062aa99ced5d6f7d661902b59b0b4e1fb29` |
| marigold `text_encoder/model.safetensors` | 680,820,760 | `305b018799a2e1dba83e9db17654309814ff4212e40b8096b237ce2e3794a132` |
| marigold `vae/diffusion_pytorch_model.safetensors` | 167,335,590 | `8d0c34f57abe50f323040f2366c8e22b941068dcdf53c8eb1d6fafb838afecb7` |

全部 40 个文件按 Hub 元数据逐项比对：字节数 100% 一致。另补拉了 `LICENSE` / `NOTICE` / `README.md` / `.gitattributes` 四个元数据文件（此前缺失或截断）。未下载 SAM、Qwen-Image-Layered、LaMa 或任何其他模型。

## 3. 环境与显存闸门

- 真实推理环境：`external/see-through/.venv`（沿用，未重装）
  - Python 3.12.10；torch 2.11.0+cu128（CUDA 可用）；diffusers 0.37.0；transformers 5.0.0；accelerate 1.13.0；safetensors 0.7.0；psd-tools 1.14.2；opencv 4.13.0；einops 0.8.2
- `pip check`：**未通过**（既有冲突，非本轮引入）：`gradio 6.32.0` / `gradio-client 2.7.2` 要求 `huggingface-hub>=1.16.0`，实际 1.7.2。CLI 推理路径不使用 gradio，未影响本次运行；按"不得把冲突写成通过"的要求如实记录。
- GPU：RTX 5070 Ti Laptop 12GB，总 12,227 MiB；加载前空闲 **11,944 MiB**，≥10.5 GB 闸门；运行期间无其他 GPU 进程。

## 4. 推理命令与参数

入口：`scripts/run_seethrough_real.py`（只做计时 / 显存采样 / 参数记录，推理逻辑全部由上游脚本执行）

```powershell
cd C:\Users\Doro\APP\repository\Layered-Lite
external\see-through\.venv\Scripts\python.exe scripts\run_seethrough_real.py `
  --srcp results\real-20261125-092906\input_test_image.png `
  --save_dir results\real-20261125-092906 `
  --resolution 512 --resolution_depth 768 --steps 30 --seed 42 `
  --layerdiff_dir models\seethrough\layerdiff3d `
  --depth_dir models\seethrough\marigold
```

上游实际 argv：

```
--srcp ...\input_test_image.png --save_dir ...\real-20261125-092906
--resolution 512 --resolution_depth 768 --inference_steps 30 --seed 42
--save_to_psd --group_offload
--repo_id_layerdiff ...\models\seethrough\layerdiff3d
--repo_id_depth ...\models\seethrough\marigold
```

- 模型版本：`seethroughv0.0.2_layerdiff3d`（`tag_version=v3`，body 13 tags + head 11 tags 两段）+ `seethroughv0.0.1_marigold`
- 精度 bf16，batch 1
- 输入：上游官方 `common/assets/test_image.png`（928×1232 RGB，动漫全身像，非敏感），`center_square_pad_resize` 到 512×512
- 输入尺寸 512×512；深度分辨率 768（模型训练分辨率）
- steps 30 / seed 42 / guidance 1.0（无 CFG 双批）
- `--group_offload`（`num_blocks_per_group=1`）

失败记录（保留）：首次运行时把默认 repo_id 传给脚本，触发 hub 查询；叠加 `HF_HUB_OFFLINE=1` 后报
`OSError: layerdifforg/seethroughv0.0.2_layerdiff3d does not appear to have a file named config.json`
（证据：`results/real-20261125-092735-failed-hub-lookup/`）。改为本地权重路径 + 不设 offline 后成功；该次失败未产生任何权重或产物。

## 5. 指标

来源：`results/real-20261125-092906/metrics.json`（退出码、`torch` 分配峰值、`nvidia-smi` 0.5 s 采样峰值）

| 指标 | 值 |
|---|---|
| 退出码 | 0 |
| 总耗时 | 340.271 s |
| LayerDiff 阶段（含加载 + body + head 两段） | 306.956 s |
| Marigold 阶段 | 32.026 s |
| PSD 组装（`further_extr`） | 1.282 s |
| 峰值显存（`nvidia-smi` 采样） | 10,400 MiB |
| 峰值显存（`torch` 分配 / 保留） | 9,868.3 / 10,216.0 MiB |
| 采样点 | 586 |

按文件时间戳可见：模型加载约 55 s（09:29:06→09:30:01 写出 `src_img.png`），body 段约 143 s，head 段约 161 s。这是旁证，不作为精确分段口径。

## 6. 输出与 PSD 复核

输出目录 `results/real-20261125-092906/`：输入副本、16 张 body/head RGBA PNG、16 张 `*_depth.png`、`info.json`、`reconstruction.png`、`input_test_image.psd`、`input_test_image_depth.psd`、`input_test_image.psd.json`、`preview_composite.png`、`psd_verify.json`、`psd_verify_psdtools127.json`、`metrics.json`、`run.log`。

`scripts/verify_psd_upstream.py` 用 `psd-tools` reopen：

| 检查 | 结果 |
|---|---|
| 画布 | 512×512 ✔ |
| 图层数 | 16（= sidecar parts 16） ✔ |
| 图层名 | 与 sidecar 完全一致 ✔ |
| 每层 bbox | 与 `xyxy` 完全一致 ✔ |
| 可见性 / opacity | 16 层全 visible、opacity 255 ✔ |
| alpha 通道 | 每层非空，且存在 alpha=0 透明像素 ✔ |
| 深度顺序 | 严格降序（back hair 0.945 → eyelash 0.176） ✔ |
| 深度 PSD | 16 层 ✔ |
| 合成保真 | PSD 合成 vs 输入（白底）MAE 2.42/255；vs `reconstruction.png` MAE 1.24/255 ✔ |

同一 PSD 在项目 `.venv` 的 psd-tools 1.27.0 下复检：`ok=true`、16 层、512×512（`psd_verify_psdtools127.json`）。

图层清单（底→顶，depth_median）：back hair 0.945、handwear 0.890、legwear 0.788、neck 0.718、footwear 0.714、bottomwear 0.690、topwear 0.631、eyebrow 0.575、eyewear 0.525、headwear 0.510、ears 0.491、face 0.490、front hair 0.318、eyewhite 0.259、irides 0.220、eyelash 0.176。

## 7. 未测项

- 1024 / 1280 分辨率（12GB 未验证；上游默认 1280）
- `--tblr_split`（handwear / eyes / ears 左右拆分，及 hair 前后拆分）：hair 分支走 `cluster_inpaint_part(inpaint='lama')`，需 LaMa 权重，本轮按工单禁止下载
- SAM body parsing（`24yearsold/l2d_sam_iter2`，未下载）
- `inference_psd_quantized.py`（NF4/bnb）与 `inference_psd_blockswap.py` 路径
- Web 工作台的真实任务链路（`app/adapters/seethrough.py` → 子进程 → 图层编辑 → 导出）未用真实权重回归；应用 `/api/health` 的 `mode` 仍为 `CODE_READY_MODEL_UNTESTED`
- 8GB / 16GB / 24GB 实机与 Adobe Photoshop 往返

## 8. 变更与副作用

- 新增 `scripts/run_seethrough_real.py`（真实运行埋点）、`scripts/verify_psd_upstream.py`（PSD reopen 复核）
- 新增 `reports/layered/phase-c.md`（本文件）
- 更新 `README.md`（状态、真实运行命令与实测数字）、`docs/VERIFICATION.md`（§8）、`docs/MODELS.md`（状态）
- `.gitignore` 增加 `results/`（运行产物不入库）
- `tests/conftest.py`：把模型路径环境变量钉到临时空目录。权重就位后，原写法（只 `pop` 环境变量）会让默认路径命中真实权重，导致 `test_health_and_model_not_ready` 与 `test_seethrough_job_rejected_without_weights` 失败；这是测试的环境依赖，不是产品逻辑问题。修正后 `pytest -q` 仍为 **18 passed、exit 0**。
- 未改动上游 `external/see-through` 源码；未改 `app/` 代码；未改全局 Python/torch/CUDA/git config
- 未 push、未建 PR/Issue/Release/tag、未注册计划任务、未改其他项目
- 磁盘：`models/seethrough` 从约 3.7 GB 增至约 13.1 GB（含日志），失败目录保留运行日志

## 9. 仓库状态

- 提交前 HEAD：`84346b6`（`Layered-Lite: 品牌名由 LayerForge 修正为 Layered…`）
- 本轮只新增一笔 DCO 提交（`git commit -s`），不改写旧提交；工作树在提交后保持干净
- 备注：`models/`、`external/` 由 `.gitignore` 忽略，权重与上游代码不入库
