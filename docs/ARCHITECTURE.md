# Architecture

Layered-Compact is a single-user local workbench with three distinct code
layers.  `app/` is the business backend: FastAPI, `JobManager`, job/layer/PSD
logic, and the official-engine adapter.  `desktop/` is the Tauri shell: it
owns the desktop process, local port selection, Python child-process
lifecycle, and window.  `external/see-through/` is the official inference
code plus its separate heavyweight Python environment.  `models/`,
`workspace/`, and `results/` are data or generated state, not additional
code layers.

The heavy model runtime stays outside the FastAPI process: the official
See-Through pipeline runs in a child Python interpreter, while the backend
only orchestrates, parses the resulting PSD, and serves the UI/artifacts.

## 1. Runtime shape

Desktop startup follows this order:

```text
Tauri main
  -> PythonProcess
  -> desktop_launch.py
  -> FastAPI app
  -> JobManager
  -> official See-Through child process
```

The resulting runtime is:

```text
Tauri window / Browser (127.0.0.1:<selected-port>)
        │
        ▼
FastAPI app (app/main.py, app/api.py)
        │  upload / job / layer / export
        ▼
JobManager (app/pipeline/jobs.py)
        │  single-worker executor, FIFO
        ├── DEMO runner ── app/pipeline/demo.py
        └── See-Through runner ── app/pipeline/runner.py
                    │ subprocess, guarded by engine.lock
                    ▼
        Official see-through repo + separate Python env
        inference/scripts/inference_psd*.py
                    │ writes PSD + depth PSD
                    ▼
        app/adapters/seethrough.py parses pixel layers
                    ▼
        app/pipeline/psd_export.py writes/verifies the final PSD
```

The project `.venv` intentionally contains only lightweight web/image/test
dependencies.  PyTorch, diffusers, transformers and the official repo are a
separate user-managed environment under `external/see-through/`.  Tauri uses
its own Rust and Node dependency manifests under `desktop/`; those
dependencies are not installed into either Python environment.  This keeps
the no-weight backend path runnable on CPU and prevents CUDA wheels from
contaminating the workbench environment.

## 2. Modules

| Module | Responsibility |
|---|---|
| `app/config.py` | Root paths, upload limits, model manifest loading, `LAYERED_*` env overrides |
| `app/errors.py` | Typed `AppError` subclasses mapped to stable HTTP codes |
| `app/models_registry.py` | Model manifest and preflight state machine; checks official repo, `inference_psd.py`, `model_index.json` markers |
| `app/capabilities.py` | Filesystem probes for optional TBLR/SAM/NF4/block-swap dependencies; never gates the core READY state |
| `app/adapters/seethrough.py` | Builds official CLI command, streams stdout for progress, terminates on cancel/timeout, parses output PSD and `_depth.psd` |
| `app/adapters/marigold.py` | Reads depth PSD only; never fakes a Marigold inference |
| `app/pipeline/layers.py` | `Layer` dataclass, alpha trim, composite, demo watermark, safe naming, depth sort/preview |
| `app/pipeline/demo.py` | Deterministic 7-layer vector character; all names `DEMO_*`, depths 0.95 → 0.34 |
| `app/pipeline/psd_export.py` | `export_psd` + `verify_psd` reopen assertions |
| `app/pipeline/jobs.py` | Queue, progress, cancellation, timeout, layer editing, `require_success` |
| `app/pipeline/runner.py` | DEMO and real See-Through orchestration; updates canvas size from official PSD |
| `app/api.py` | HTTP routes and upload/artifact registries |
| `app/main.py` | FastAPI entry, exception handlers, static mount, `GET /` |
| `app/static/*` | Dark two-column UI |
| `desktop/src-tauri/src/main.rs` | Tauri entry and desktop-shell wiring |
| `desktop/src-tauri/src/python_process.rs` | Python backend child-process lifecycle |
| `desktop/src-tauri/src/port_manager.rs` | Local backend port selection |
| `desktop/src-tauri/src/window.rs` | Desktop window creation and navigation |
| `scripts/dev_smoke.py` | Starts real uvicorn, exercises API end-to-end, shuts down |

## 3. Job lifecycle

```text
submit() -> QUEUED -> RUNNING -> SUCCEEDED
                       │  ├── FAILED (engine error / exception)
                       │  ├── CANCELLED (user cancel, checked between stages)
                       │  └── TIMEOUT (timeout_s exceeded)
```

- A single-worker `ThreadPoolExecutor` serializes jobs in FIFO order; the
  batch coordinator does not add a second GPU execution pool.
- `ProgressReporter.update(percent, stage, message)` is thread-safe.
- `ProgressReporter.check()` raises `JobCancelled`/`JobTimeout` at stage
  boundaries.  The See-Through adapter calls it while reading child stdout,
  and terminates the child process on either signal.
- `timeout_s` is per job (60–3600 s).  The default is 900 s.
- Layer edits (`PATCH name/visible`, reorder, depth sort) are allowed only on
  a `SUCCEEDED` job; otherwise `JOB_NOT_EDITABLE` (409).
- The worker writes all job state under `workspace/jobs/<job_id>/`; artifacts
  go to `workspace/artifacts/<job_id>/`.

### 3.1 Persistent CLI batch state machine (Scheme A)

The serial CLI batch uses a persistent JSON manifest with these item states:

| State | Meaning |
|---|---|
| `QUEUED` | Item is persisted and waiting for its turn. |
| `RUNNING` | Item owns the active execution slot. |
| `RETRY_WAIT` | A transient failure is eligible for another bounded attempt. |
| `INTERRUPTED` | The previous process stopped before the item reached a terminal state. |
| `SUCCEEDED` | Execution completed and the artifact/sidecar integrity check passed. |
| `FAILED` | A non-transient error occurred or the retry budget was exhausted. |
| `CANCELLED` | The item was cancelled before successful completion. |

Manifest and `latest.json` updates are published by atomic JSON replacement,
so a restart cannot expose a partially written manifest as valid state.  Each
item has a stable `item_key` persisted in the manifest; it identifies the
logical input plus effective parameters, not merely a display filename or
stem.  A changed input or changed effective parameters must not reuse an old
success.

Only transient errors may enter `RETRY_WAIT`, and retries are bounded by
`--max-attempts`.  Deterministic validation, missing-capability, and artifact
integrity failures are terminal rather than retryable.  On restart, items
left in a non-terminal running state are recovered as `INTERRUPTED` and can
be requeued by `--resume`; terminal successes are reused only when the
artifact and its sidecar hashes still match.

Official-engine execution is serialized across processes with a user-level
`engine.lock` (`LAYERED_ENGINE_LOCK` can override it), so changing
`LAYERED_WORKSPACE` does not create an independent GPU lane.  The VRAM gate is
evaluated after the lock is acquired and immediately before the official child
process starts, so a process that waited for the lock does not rely on a stale
pre-wait memory reading.

Batch manifests have a separate per-output-directory (or per-state-file) lock.
It covers manifest recovery and the complete read-modify-write batch loop; the
lock order is always batch lock first, engine lock second.  Shutdown requests
cancellation and waits for a bounded interval, then reports unfinished job IDs;
it does not claim to forcibly terminate a non-daemon worker thread stuck in an
uninterruptible call.

## 4. Preflight and model honesty

`ModelRegistry.preflight("seethrough")` requires:

1. official repo directory exists;
2. `inference/scripts/inference_psd.py` exists;
3. `models/seethrough/layerdiff3d/model_index.json` exists;
4. `models/seethrough/marigold/model_index.json` exists.

Missing items are returned individually with paths and download hints.  The
state is `NOT_READY`, `POST /api/models/seethrough/load` returns 409
`MODEL_NOT_READY`, and `POST /api/jobs` with `mode=seethrough` is rejected
before a job is queued.  There is no code path that returns fake decomposed
layers when weights are missing.

Marigold is also preflighted separately; Qwen-Image-Layered is always
`NOT_READY` with `scope` reason because it is comparison-only and 20B.

### 4.1 Optional capabilities are a separate contract

`probe_optional_capabilities()` returns one record per optional path and is
attached to `/api/models` as `optional_capabilities`:

| Key | Dependency probed | Missing means |
|---|---|---|
| `tblr_split` | LaMa checkpoint (`torch.hub` cache or `LAYERED_LAMA_CKPT`) | hair/hand/ear/eye split would fail inside upstream `further_extr` |
| `sam_body` | `sam_body` weight dir, `parse_live2d.py`, `detectron2`/`mmcv`/`mmdet` | SAM parsing entry unusable |
| `nf4` | NF4 pre-quantized repos, `bitsandbytes`, `inference_psd_quantized.py` | 8GB NF4 path unusable; bf16 weights are not a substitute |
| `blockswap` | `inference_psd_blockswap.py` + bf16 weights | 8GB block-swap path unusable |

Rules enforced by tests:

- a blocked optional capability never appears in the core `missing` list and
  never changes `state`; the READY reason only appends a count;
- requesting a blocked path (`tblr_split=true`, `low_vram_mode=nf4|blockswap`)
  on `POST /api/jobs` returns 409 `OPTIONAL_CAPABILITY_UNAVAILABLE` before the
  job is queued; the adapter repeats the guard before spawning a subprocess;
- `real_run_verified=false` is reported for every optional path, even when its
  dependencies are present (block swap on this host).

Per-mode argv is declared in `MODE_COMMANDS` because the three upstream scripts
do not share flags: NF4 uses `--quant_mode nf4` + `--num_inference_steps` and
requires the NF4 weight dirs; block swap uses `--num_inference_steps` and has no
`--repo_id_depth` (the depth repo is hardcoded upstream).

## 5. DEMO semantics

`app/pipeline/demo.py` draws a deterministic anime-style character from
Pillow primitives into 7 RGBA layers:

`DEMO_back_hair` → `DEMO_clothing` → `DEMO_limbs` → `DEMO_face` →
`DEMO_eyes` → `DEMO_front_hair` → `DEMO_ribbon`

All layers carry `demo=True` and a `depth` value.  The composite endpoint
stamps a visible `DEMO` label and sets `X-Layered-Demo: true`.  PSD/PNG
filenames are prefixed `DEMO_`.  The UI displays the notice
“DEMO 合成示例，不代表真实拆层；真实 See-Through 模型未运行。”  This is a
pipeline/PSD test fixture, not a model result.

## 6. PSD write and reopen verification

`export_psd(path, layers, canvas_size)`:

1. `PSDImage.new(mode="RGBA", size=(width, height), depth=8)`.
2. Sort by `order` ascending; each `create_pixel_layer` is appended to the
   top, so the final reopened order is background → foreground.
3. Each layer's RGBA pixels are cropped to its alpha bbox and placed at
   `top`/`left`; `visible` is preserved.
4. `save()`.

`verify_psd` reopens with `PSDImage.open` and checks:

- file exists and is non-empty;
- canvas size;
- layer count and names;
- per-layer bbox;
- visibility flags;
- every layer has a raw alpha channel, and its alpha pixels equal the source;
- every layer's full RGBA pixels equal the resized source, including hidden layers;
- composite sample agreement ≤2/255.

If any check fails, the API removes only the current attempt's temporary file
and returns 500 `PSD_VERIFY_FAILED`; previously published artifacts are never
deleted or overwritten.  For persistent CLI batch items, `SUCCEEDED`
additionally requires the artifact and its sidecar to record matching hashes;
a missing or mismatched sidecar is not a reusable success.

Important implementation note: a probe on psd-tools 1.27.0 showed that
`PSDImage.new(mode="RGB")` reopens with all layer alpha = 1 (opaque).  The
project therefore uses `mode="RGBA"`; this is covered by tests and
`docs/VERIFICATION.md`.

## 7. API and security posture

- Only the run scripts bind `127.0.0.1`; `app/main.py` does not open a public
  socket itself.
- Upload limits: PNG/JPEG only, 64–4096 px per side, ≤16 MP, ≤25 MB.
- Filenames are generated from UUIDs, not user-provided paths.
- Layer names are sanitized for download filenames; duplicate names return
  409.
- Artifacts are addressed by random 12-hex IDs; no path traversal via
  user-supplied paths.
- No cloud calls, no telemetry, no model download on startup.
- `POST /api/system/unload` refreshes preflight; the real engine is a child
  process and is terminated when the job ends/cancels/times out.

## 8. Failure modes

| Failure | Behavior |
|---|---|
| Missing weights/repo | `NOT_READY`, 409 `MODEL_NOT_READY`; no fake layers |
| Requested optional path blocked | 409 `OPTIONAL_CAPABILITY_UNAVAILABLE` with per-item reason; core state untouched |
| Bad upload | 415 `UNSUPPORTED_IMAGE` or 400 `INVALID_IMAGE`; size/px limits |
| Bad job params | 422 `VALIDATION_ERROR` |
| Duplicate layer name | 409 `LAYER_NAME_CONFLICT` |
| Edit before success | 409 `JOB_NOT_EDITABLE` |
| User cancel | child terminated; job `CANCELLED` |
| Timeout | child terminated; job `TIMEOUT` |
| Official script non-zero | `ENGINE_RUN_FAILED` with stderr tail |
| PSD reopen mismatch | file deleted; 500 `PSD_VERIFY_FAILED` |
| Missing depth | 404 `DEPTH_UNAVAILABLE` |
