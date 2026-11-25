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
C:/Users/Doro/APP/repository/VOSR2-Flash/.venv/Scripts/python.exe scripts/browser_real.py `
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
