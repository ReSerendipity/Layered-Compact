# CLI 真实 512 闭环冒烟记录

日期：2026-11-26
命令：

```
.venv/Scripts/python.exe app/integrated_app/cli.py layers run \
  -i <real_input.png> --mode seethrough --resolution 512 \
  --low-vram-mode group_offload --no-tblr --steps 10 --seed 42 --timeout 2400 --json
```

## 结果

| 项 | 值 |
|---|---|
| 退出码 | 0 |
| `ok` / `error` | `true` / 无 |
| engine / demo | `SEE_THROUGH` / `false`（真实拆层，非 DEMO） |
| job_id | `a3246bd17ecf` |
| status | SUCCEEDED |
| 图层数 | 17 |
| 图层 PNG reopen | 17/17 全部 `Image.open().load()` 通过 |
| 深度数据 | 17/17 层均有 `depth` 字段 |
| 画布 | 512×512 |
| 首层（最远） | `wings`，386×342，depth≈0.945 |
| 源 PSD | `workspace/jobs/a3246bd17ecf/engine_out/abf7ac176a72.psd`（1.87MB） |
| 深度 PSD | `abf7ac176a72_depth.psd`（366KB） |
| 墙钟 | 1197s ≈ 19.9 分钟（steps=10） |
| 参数 | group_offload / resolution=512 / depth_resolution=768 / tblr_split=false / seed=42 |

## 测量条件与 KPI 说明

- 本机 GPU 被用户的 ComfyUI-aki-v3.2（PID 37968，占约 8GB 显存）并发占用，
  绝对墙钟显著高于历史基线（无负载时 30 steps 约 340s）。本记录**不冒充性能基准**。
- 引擎日志中模型加载计数很高（grep loading/model ≈2199 行）——**印证 S3 方案 B**：
  真实引擎以子进程执行官方 `inference_psd.py`，每个任务重新加载 9.5GB/3.1GB 权重；
  HTTP 复用只省服务启动与提供跨命令任务共享，不省权重加载。
- 第一次尝试（30 steps / timeout=900s）在并发测试负载下于 20/30 steps 处超时（TIMEOUT），
  非引擎缺陷；第二次独占 GPU、降 steps 至 10、超时放宽至 2400s 后成功。
- 人眼定性：图层语义名（wings / back hair / handwear / legwear / face / eyebrow / ears 等）
  与输入动漫插画的部位一致，深度值呈合理降序（远→近），`demo=false` 无 DEMO 水印；
  产物为官方 See-Through 子进程产出的真实 PSD 解析结果。**未做逐像素质量断言**——
  分层/发丝边缘质量需人眼复核，数值指标仅作回归证据。

## CLI 路径覆盖

本次走的是 S2 直调路径（`layers run` → `_submit_wait_action` → `JobManager` → `SeeThroughAdapter`）。
HTTP 复用路径（S3）由 DEMO 512 实测覆盖（`mode=remote`），真实权重的 HTTP 路径未单独跑
（架构上两者共用同一 JobManager，只有入口不同）。
