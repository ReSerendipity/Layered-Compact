# Verification record

Date: 2026-11-24 (UTC+8)
Host: Windows, local PC `DESKTOP-R3BNNVQ`
Project: `C:/Users/Doro/APP/repository/Layered-Compact`
Status: `MODEL_TESTED` (real See-Through at 512 on this host; CLI §8 and web
workbench §9.  App runtime label `CODE_READY_MODEL_UNTESTED` is unchanged.)

Weights are user-supplied under `models/` and never committed; see §8 for the
download record.  §9 records the web-workbench acceptance with real weights.

## 1. Environment

| Item | Value |
|---|---|
| Python | 3.12.10 (`C:\Python312\python.exe`) |
| Project venv | `.venv` |
| FastAPI | 0.165.0 |
| Uvicorn | 0.54.0 |
| Pillow | 13.0.0 |
| NumPy | 2.5.5 |
| psd-tools | 1.27.0 |
| pytest | 9.2.0 |
| HTTPX | 0.28.1 |
| Torch | **not installed** in project venv (intentional) |

`pip install -r requirements.txt` currently resolves with all requirements
satisfied (exit 0).

## 2. Automated tests

Command:

```powershell
cd C:\Users\Doro\APP\repository\Layered-Compact
.venv\Scripts\python.exe -m pytest
```

Result: **18 passed, 1 warning, exit 0** (2.75 s).  The warning is Starlette's
`httpx` deprecation notice; it does not affect behavior.

Note (2026-11-25): `tests/conftest.py` now pins every model path env var to a
temporary empty directory, so the NOT_READY contract is asserted even on a host
that has real weights under `models/`.  Before this fix two API tests failed on
such a host — the weights were legitimately present, so the old tests were
environment-dependent rather than wrong.

Breakdown:

| File | Tests | What is actually asserted |
|---|---:|---|
| `tests/test_layers.py` | 5 | alpha trim/size, RGBA composite, DEMO watermark pixel diff, duplicate/empty layer names, depth sorting and preview |
| `tests/test_psd_export.py` | 3 | PSD reopen structure, wrong-name detection, wrong-canvas detection |
| `tests/test_jobs.py` | 4 | cancel, timeout, success/progress, `require_success` rejects a queued job |
| `tests/test_api.py` | 6 | health/model `NOT_READY`, upload type/size/format validation, seethrough rejected without weights, full DEMO flow + PNG/PSD export, forced PSD verification failure branch, job input validation |
| **Total** | **18** | |

R5-A (2026-11-25) added `tests/test_resolution_and_capabilities.py` (42 cases);
the suite now collects **63** cases — see §10.

Key assertions include:

- PSD canvas `(W,H)`, pixel layer count, exact layer names, per-layer bbox,
  visibility flags, alpha channel presence, alpha=0 transparency, and composite
  sample delta ≤2/255.
- The PSD failure branch is forced with a monkeypatched `verify_psd`; the API
  returns 500 `PSD_VERIFY_FAILED`, deletes the unverified file, and does not
  append a PSD artifact.
- DEMO layers are all `demo=True` and `DEMO_`-prefixed; the composite endpoint
  returns `X-Layered-Demo: true`.
- Invalid uploads: `.txt` → 415 `UNSUPPORTED_IMAGE`; fake PNG header → 400
  `INVALID_IMAGE`; 32×32 below minimum → 400; resolution 999 → 422
  `VALIDATION_ERROR`.
- Job cancellation and timeout are exercised at the real thread/queue level,
  not just by mocking status strings.

## 3. Development-mode smoke

Command:

```powershell
.venv\Scripts\python.exe scripts\dev_smoke.py
```

The script starts a **real uvicorn** process on `127.0.0.1:8877`, waits for
health, and then exercises the API.  Result: **exit 0**, `"ok": true`.

Checks (all true):

1. `/api/health` status `ok`; mode `CODE_READY_MODEL_UNTESTED`; See-Through
   `NOT_READY`, DEMO `READY`.
2. `GET /` contains `Layered-Compact`.
3. `/api/models` reports See-Through `NOT_READY` with missing repo/weights
   hints.
4. Upload 512×512 PNG succeeds (201).
5. `POST /api/jobs` mode `demo` returns 202; poll reaches `SUCCEEDED`,
   progress 100, engine `DEMO`, 7 layers.
6. All returned layers have `DEMO_` names and `demo: true`.
7. `/composite.png` returns 512×512 PNG and `X-Layered-Demo: true`.
8. PNG export returns a non-empty artifact.
9. PSD export reopens and verifies: layer count 7, PSD size 512×512, all 10
   checks true.
10. `/api/system/unload` returns `released: true`.

Captured smoke JSON is in the agent workspace as `dev_smoke_result.json`
(diagnostic file, intentionally outside the project).

## 4. UI smoke

A real Edge headless screenshot was taken against the running development
server at 1440×1200.  It showed:

- dark two-column workbench;
- input drop zones and “尚未导入原图” state;
- model cards with See-Through / Marigold / Qwen `NOT_READY`, DEMO `READY`;
- parameter panel, preview checkerboard, empty layer state, export buttons;
- top status badge `CODE_READY_MODEL_UNTESTED`.

Screenshot file: agent workspace `ui_smoke.png` (not committed).

## 5. PSD probe and the RGB/RGBA correction

Before writing `app/pipeline/psd_export.py`, a probe was run with psd-tools
1.27.0:

- `PSDImage.new(mode="RGB", ...)` + RGBA pixel layers → reopen alpha becomes
  all 1; layer transparency is lost.  This contradicts the tentative wording in
  the phase-A report §5.2 and would have produced a misleading PSD.
- `PSDImage.new(mode="RGBA", ...)` → reopen preserves alpha (`min=0`,
  `max=1`); bbox, visibility, creation order, and composite pixels were checked.
- Therefore the implementation uses `mode="RGBA"` and the test suite asserts
  transparent alpha pixels.  This is an intentional correction from the
  phase-A proposal, not a silent deviation.

## 6. What was NOT executed at the 2026-11-24 baseline

- **真实 See-Through 推理：未执行：未下载权重。**
- No LayerDiff 3D, Marigold fine-tune, SAM Body Parsing, or Qwen-Image-Layered
  weight was downloaded.
- No GPU peak/time measurement on 8/12/16/24 GB; the VRAM table is upstream
  evidence, not this project's measurement.
- No bitsandbytes NF4 Windows test.
- No Adobe Photoshop round-trip comparison; only psd-tools reopen.
- No browser-driven click-through test of importing and exporting; the UI was
  loaded and visually checked, while the full flow was verified through the
  real HTTP API.

Section 8 supersedes the first three bullets for the 512 CLI path only.

## 7. Reproduce

```powershell
cd C:\Users\Doro\APP\repository\Layered-Compact
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pytest
.venv\Scripts\python.exe scripts\dev_smoke.py
.\run_dev.cmd
```

Expected: 18 passed; smoke exit 0 with 10/10 checks true; UI at
`http://127.0.0.1:8765/` shows `CODE_READY_MODEL_UNTESTED` and DEMO `READY`.

## 8. Real See-Through inference (2026-11-25)

Host: Windows `DESKTOP-R3BNNVQ`, RTX 5070 Ti Laptop 12GB (12227 MiB), idle
11944 MiB before the run.  Environment: `external/see-through/.venv`, Python
3.12.10, torch 2.11.0+cu128, diffusers 0.37.0, transformers 5.0.0,
accelerate 1.13.0, psd-tools 1.14.2.

Weights (both `HF_ENDPOINT=https://hf-mirror.com`, ranged resume download,
recorded in `models/seethrough/download-r2.log`):

| Repo | Files | Bytes | SHA256 of large binaries |
|---|---:|---:|---|
| `layerdifforg/seethroughv0.0.2_layerdiff3d` | 24 | 10,159,649,987 (9.462 GiB) | unet `05b5cd5e…b8f1d`, text_encoder `e4c36502…0237d`, text_encoder_2 `b361da6f…23a21`, trans_vae `925ffed4…e0b7`, vae `ce4b137a…ccc1` |
| `24yearsold/seethroughv0.0.1_marigold` | 16 | 3,276,274,643 (3.051 GiB) | unet `baf19abc…fb29`, text_encoder `305b0187…4a132`, vae `8d0c34f5…ecb7` |

Every weight file matches the Hub LFS size; all five/three binaries above were
hashed locally and equal the Hub LFS SHA256.  No SAM or Qwen-Image-Layered
weight was downloaded.

Command (harness adds timing/VRAM probes only; the pipeline itself is upstream
`inference_psd.py`):

```powershell
external\see-through\.venv\Scripts\python.exe scripts\run_seethrough_real.py `
  --srcp results\real-20261125-092906\input_test_image.png `
  --save_dir results\real-20261125-092906 `
  --resolution 512 --resolution_depth 768 --steps 30 --seed 42 `
  --layerdiff_dir models\seethrough\layerdiff3d `
  --depth_dir models\seethrough\marigold
```

Effective upstream argv: `--save_to_psd --group_offload --resolution 512
--resolution_depth 768 --inference_steps 30 --seed 42`, bf16, batch 1,
`tag_version=v3` (body pass 13 tags + head pass 11 tags).

Result: **exit 0**, 340.3 s total (LayerDiff 307.0 s, Marigold 32.0 s, PSD
assembly 1.3 s).  Peak `torch` allocated 9868 MiB, reserved 10216 MiB;
`nvidia-smi` sampling (0.5 s interval) peaked at 10400 MiB.

Outputs in `results/real-20261125-092906/`: input copy, 16 body/head PNGs +
16 depth PNGs, `info.json`, `reconstruction.png`, `input_test_image.psd`,
`input_test_image_depth.psd`, `.psd.json`, `preview_composite.png`,
`psd_verify.json`, `psd_verify_psdtools127.json`, `metrics.json`, `run.log`.

PSD reopen (`scripts/verify_psd_upstream.py`) — all true under psd-tools 1.14.2
and again under the project venv's 1.27.0:

- canvas 512×512; 16 pixel layers; names equal to the 16 sidecar parts;
- per-layer bbox equals `xyxy` in `.psd.json`; all layers visible, opacity 255;
- every layer has a non-empty alpha channel and alpha=0 pixels;
- depth ordering descending (`back hair` 0.945 → `eyelash` 0.176);
- depth PSD also has 16 layers;
- flattened PSD vs input RGBA over white: MAE 2.42/255; PSD vs upstream
  `reconstruction.png`: MAE 1.24/255.

Not covered: 1024/1280 resolution, `--tblr_split` (hair split calls LaMa, which
was not downloaded), SAM body parsing, and NF4 / block-swap paths.  The web
workbench path is covered separately in §9.

## 9. Web workbench acceptance with real weights (2026-11-25)

Same host and weights as §8.  Service bound to `127.0.0.1:8875`; the state
endpoint reported See-Through `READY` with `missing=[]`.  Browser: system Edge
via Playwright (channel `msedge`, headless, 1440×1000).

Command:

```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8875
.venv\Scripts\python.exe scripts/browser_real.py `
  --base-url http://127.0.0.1:8875 `
  --input results\real-20261125-092906\input_test_image.png `
  --output-dir results\browser-real-<ts> --timeout 1800
```

The run selects 512 in `#resolution`, `group_offload` in `#lowVramMode`, clears
`#tblrSplit`, uploads through `#sourceInput`, clicks `#runRealBtn`, waits for
`已完成` and >1 layer row, exports PSD and downloads it through the page.

Result: job `SUCCEEDED` (engine `SEE_THROUGH`, 16 layers, canvas 512×512) in
275 s; `acceptance.json` `ok=true` with all real-stage assertions true
(`resolution_512_sent=true`, `sent=512`, `no_demo=true`, `artifact_valid=true`,
`no_third_party_requests=true`).  GPU sampled every 3 s peaked at 10,354 MiB
(free min 1,591 MiB).  Downloaded `layered_<job>.psd` is 1,450,434 bytes,
sha256 `36f79b25632adc7a1383dbb2292489fb3c908d29a589883ece5e4ba7937e660a`,
equal to the server-side artifact; reopened under psd-tools 1.27.0 with 16
pixel layers, 512×512 canvas and non-empty composite.  Console had only the
pre-existing `/favicon.ico` 404; `pageerror.log` is empty.

Two adapter defects were found on this path and fixed: the engine subprocess
needed `common/` on `PYTHONPATH` (the bundled venv's `live2d_common` editable
install pointed outside this checkout), and the canvas size was read from a
variable local to `_read_psd`.  Engine stdout now persists to
`engine_out/engine.log`.

Not covered here: 1024/1280, `--tblr_split`, NF4 / block swap, SAM body
parsing, multi-image batches, and Photoshop-side comparison.

## 10. Phase R5-A (2026-11-25): resolution plumbing and optional capability honesty

Scope guard: no weight was downloaded, no real layer decomposition ran, no
browser real-stage job was started.  Everything below is code, unit tests and
the prepare stage.

### 10.1 Code changes

- ``app/capabilities.py`` (new): filesystem-only probes for TBLR (LaMa
  checkpoint), SAM body parsing (weight + ``parse_live2d.py`` + runtime
  packages), NF4 (pre-quantized repos + ``bitsandbytes``) and block swap
  (upstream script + bf16 weights).  Probes never touch the core READY gate.
- ``app/models_registry.py``: ``/api/models`` now carries
  ``optional_capabilities`` per model; READY reasons append
  "可选能力缺失 N 项" without polluting core ``missing``.
- ``app/adapters/seethrough.py``: per-mode argv whitelist (``MODE_COMMANDS``)
  and a capability guard before any subprocess starts.  This fixes latent
  argparse mismatches: the quantized/blockswap scripts use
  ``--num_inference_steps`` (not ``--inference_steps``) and the blockswap
  script has no ``--repo_id_depth``.
- ``app/api.py`` + ``app/errors.py``: ``POST /api/jobs`` returns 409
  ``OPTIONAL_CAPABILITY_UNAVAILABLE`` when a requested optional path is
  blocked, instead of letting a multi-minute run fail at PSD assembly.
- ``scripts/browser_real.py``: ``--resolution`` (512/768/1024/1280, default
  512); non-512 real stage re-checks VRAM via ``nvidia-smi`` and exits 2 when
  the tier is missing.  Prepare stage records the requested/selected/sent
  resolution.
- ``scripts/dev_smoke.py``: model isolation now also pins NF4/SAM paths.

### 10.2 Unit tests

Command: ``.venv\Scripts\python.exe -m pytest -q``

Result: **63 collected, 63 passed**, exit 0 (the only warning is Starlette's
pre-existing httpx deprecation notice).  New file
``tests/test_resolution_and_capabilities.py`` (42 cases) asserts:

- ``JobParams`` accepts 512/768/1024/1280 and rejects 640/900/2048/4096;
- every resolution reaches the adapter argv unchanged for all four modes, with
  ``--resolution_depth``/``--seed`` also intact; the HTML select exposes all
  four options;
- ``--tblr_split`` follows the switch for all modes;
- ``group_offload`` flag only for bf16-explicit and group_offload mode;
- NF4 argv uses ``--quant_mode nf4`` + ``--num_inference_steps`` and NF4 weight
  dirs, never ``--inference_steps``/``--group_offload``;
- block swap argv has no ``--repo_id_depth``/``--inference_steps``;
- synthetic engine trees (temporary dirs, stub scripts, stub ``model_index.json``)
  show TBLR/NF4 blocked without LaMa/bitsandbytes/pre-quantized weights, and
  available when those stubs exist — while core READY never changes;
- optional items never appear in core ``missing``;
- API returns 409 ``OPTIONAL_CAPABILITY_UNAVAILABLE`` for blocked NF4/TBLR
  (fake registry, so no job is ever queued).

### 10.3 Development smoke

``.venv\Scripts\python.exe scripts\dev_smoke.py`` → exit 0, ``ok: true``,
**10/10 checks true** (health, index, seethrough NOT_READY, upload, DEMO job,
DEMO-labelled layers, composite PNG, PNG export, PSD reopen, unload).
Raw JSON: agent workspace ``dev_smoke_r5.json`` (diagnostic, not committed).

### 10.4 Browser prepare-only

Service: isolated empty model dirs, `uvicorn` on ``127.0.0.1:8875``, See-Through
``NOT_READY``.  Browser: system Edge via Playwright (channel ``msedge``,
headless 1440×1000).  Run: `results/browser-prep-r5-20261125-214107`.

``acceptance.json``: ``ok=true``, ``error=""``.  Key checks: status_not_ready,
model_list_loaded, notready_visible, source_upload_preview,
runreal_disabled_in_not_ready, no_job_created, resolution_512_available,
resolution_option_present (512), default_resolution_preserved (1280),
screenshots_valid, no_third_party_requests — all true.
``resolution_value_sent`` is false as expected: the prepare stage never submits
a job.

### 10.5 VRAM gate probe (this host)

`nvidia-smi`: total 12227 MiB / free 11944 MiB (11.94 / 11.66 GiB).

| Tier | Threshold (GiB) | Gate |
|---|---:|---|
| 512 | 10.5 | pass |
| 768 | 11.5 | pass |
| 1024 | 14.0 | fail |
| 1280 | 16.0 | fail |

`--resolution 2048` is rejected by argparse with exit 2.  On this 12GB host a
real 1024/1280 browser run would exit 2 before submitting a job; no such run was
attempted in R5-A.

### 10.6 Optional capability state on this host

`/api/models` → See-Through ``READY`` (bf16 weights + repo present);
``state_reason`` ends with "可选能力缺失 3 项（tblr_split, sam_body, nf4），不影响核心 READY".

| Capability | State | Reason (short) |
|---|---|---|
| tblr_split | BLOCKED | LaMa ``lama_large_512px.ckpt`` not in torch.hub cache |
| sam_body | BLOCKED | SAM weight dir absent; detectron2/mmcv/mmdet not installed |
| nf4 | BLOCKED | NF4 pre-quantized repos absent; bitsandbytes absent in official env |
| blockswap | AVAILABLE | upstream script + bf16 weights present; **not regressed** |

### 10.7 Still not executed

- Real 1024/1280/768 inference; only argv plumbing and schema are verified.
- TBLR hair/hand/ear/eye split (LaMa missing).
- SAM body parsing (weight + runtime missing).
- NF4 quantized path (pre-quantized weights + bitsandbytes missing).
- block swap real 8GB run (command and script presence only).
- No weight download and no Adobe Photoshop comparison in this phase.

## 11. 本轮批量续跑改动验收

验收日期：2026-11-28（UTC+8）。代码基线 `5b4be93` 之上的未提交工作区改动。

### 11.1 已执行验收

| 检查 | 命令 | 结果 |
|---|---|---|
| Python 全量测试 | `.venv\Scripts\python.exe -m pytest -q` | **181 collected，181 passed，exit 0**；1 个既有 Starlette/httpx 弃用警告 |
| Ruff | `.venv\Scripts\python.exe -m ruff check .` | **通过，exit 0** |
| mypy | `$env:PYTHONUTF8='1'; .venv\Scripts\python.exe -m mypy app/integrated_app` | **5 个源文件无问题，exit 0** |
| HTTP DEMO 冒烟 | `.venv\Scripts\python.exe scripts\dev_smoke.py` | **10/10 true，exit 0**；含上传、DEMO 任务、PNG、PSD reopen、unload |
| 真实 CLI 批量续跑 | 临时目录内 3 个输入（含同 stem PNG/JPEG），DEMO 模式连续执行两轮，第二轮 `--resume` | 首轮 **3 succeeded / 0 failed**；第二轮 **3 succeeded / 0 failed / 3 resumed**；产物 3 个且 mtime 未变化 |
| 补丁格式 | `git diff --check` | **通过** |

CLI 验收使用临时输入、临时 workspace 与临时输出目录，不读取或修改用户历史产物。批量锁冲突、A→B→恢复 A、损坏产物后继续后续项、重试上限、参数归一化、跨进程引擎锁、显存不足硬失败、PSD 像素篡改与损坏文件等均由自动化测试覆盖。

### 11.2 自动化验收边界

- DEMO/fake/temp 自动化覆盖持久 JSON 清单、批量状态机、稳定 `item_key`、瞬态错误有界重试、重启恢复、跨进程 `engine.lock` 与 batch 锁、显存门禁顺序、artifact sidecar 哈希一致性、PSD 全层像素校验和唯一 artifact 原子导出。
- 测试不启动真实模型；真实 See-Through 的 512 历史证据仍以 §8–§9 为准，本轮不新增真实推理结论。
- 桌面 Rust 代码本轮未修改，未重复运行断点前的 38 项 Rust 基线测试。

### 11.3 未验证边界

- **真实 See-Through 模型未验证**：本小节不新增任何真实推理、1280、NF4 或 block swap 结论。
- **Tauri/Web UI 未验证**：批量续跑改动没有桌面端或浏览器端实机验收结论。
- **Photoshop 未验证**：artifact/PSD 哈希与 reopen 检查不等同于 Photoshop 像素级验收。
- **强制进程退出未验证**：shutdown 会请求取消并有界等待，返回未完成 job ID；不保证强制终止卡在不可中断调用中的非 daemon worker 线程。
- **上传解析前限额与 CSRF 未加固**：本轮保留本地单用户边界，未引入 ASGI 请求体配额或鉴权协议变更。
