# Verification record

Date: 2026-11-24 (UTC+8)
Host: Windows, local PC `DESKTOP-R3BNNVQ`
Project: `C:/Users/Doro/APP/repository/LayerForge-Lite`
Status: `CODE_READY_MODEL_UNTESTED`

No model weight was downloaded.  The real See-Through path is **not** claimed
as tested.  This record is intentionally limited to what can be reproduced
without weights.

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
cd C:\Users\Doro\APP\repository\LayerForge-Lite
.venv\Scripts\python.exe -m pytest
```

Result: **18 passed, 1 warning, exit 0** (2.75 s).  The warning is Starlette's
`httpx` deprecation notice; it does not affect behavior.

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
  returns `X-LayerForge-Demo: true`.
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
2. `GET /` contains `LayerForge-Lite`.
3. `/api/models` reports See-Through `NOT_READY` with missing repo/weights
   hints.
4. Upload 512×512 PNG succeeds (201).
5. `POST /api/jobs` mode `demo` returns 202; poll reaches `SUCCEEDED`,
   progress 100, engine `DEMO`, 7 layers.
6. All returned layers have `DEMO_` names and `demo: true`.
7. `/composite.png` returns 512×512 PNG and `X-LayerForge-Demo: true`.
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

## 6. What was NOT executed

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

## 7. Reproduce

```powershell
cd C:\Users\Doro\APP\repository\LayerForge-Lite
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pytest
.venv\Scripts\python.exe scripts\dev_smoke.py
.\run_dev.cmd
```

Expected: 18 passed; smoke exit 0 with 10/10 checks true; UI at
`http://127.0.0.1:8765/` shows `CODE_READY_MODEL_UNTESTED` and DEMO `READY`.
