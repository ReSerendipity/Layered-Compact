# Third-party notices

LayerForge-Lite does not vendor upstream model code or weights.  The table
below records the third-party components that are either installed as Python
dependencies or invoked/downloaded separately by the user.  License texts and
copyright notices remain with their respective owners.

Access date for URL-based checks: **2026-11-24** (UTC+8).

## 1. Runtime Python dependencies

| Component | Used for | License | Source |
|---|---|---|---|
| FastAPI | HTTP API | MIT | https://github.com/fastapi/fastapi |
| Starlette (transitive) | ASGI toolkit | BSD-3-Clause | https://github.com/encode/starlette |
| Uvicorn | Local ASGI server | BSD-3-Clause | https://github.com/encode/uvicorn |
| Pillow | Image decode/encode, RGBA handling | HPND | https://python-pillow.org |
| NumPy | Alpha/composite array math | BSD-3-Clause | https://numpy.org |
| psd-tools | PSD write and reopen verification | MIT | https://github.com/psd-tools/psd-tools |
| python-multipart | Multipart upload parsing | Apache-2.0 | https://github.com/Kludex/python-multipart |
| PyYAML | Model manifest parsing | MIT | https://pyyaml.org |
| pytest | Test runner | MIT | https://pytest.org |
| HTTPX | Test client transport and smoke script | BSD-3-Clause | https://www.python-httpx.org |

These are development/runtime dependencies only; they are not model weights.

## 2. Upstream model projects (not bundled)

| Component | Role | Code license | Weight license | Weight URL |
|---|---|---|---|---|
| See-Through | Official inference pipeline and PSD writer | Apache-2.0 | — | https://github.com/shitagaki-lab/see-through |
| LayerDiff 3D | Anime layer generation | — | Open RAIL++-M (conservative; HF tag says apache-2.0) | https://huggingface.co/layerdifforg/seethroughv0.0.2_layerdiff3d |
| Marigold anime fine-tune | Depth estimation for ordering | — | Open RAIL++-M (inherited; no standalone model card) | https://huggingface.co/24yearsold/seethroughv0.0.1_marigold |
| Marigold base | Base depth model / license reference | Apache-2.0 (code) | CreativeML Open RAIL++-M | https://huggingface.co/prs-eth/marigold-depth-v1-1 |
| SAM Body Parsing | Optional body-part annotation | — | Apache-2.0 (per user baseline) | https://huggingface.co/24yearsold/l2d_sam_iter2 |
| Qwen-Image-Layered | Comparison only, not connected | Apache-2.0 | Apache-2.0 | https://huggingface.co/Qwen/Qwen-Image-Layered |

## 3. License notes

- **LayerDiff 3D**: the Hugging Face model card carries the `apache-2.0` tag,
  but the weight is SDXL-derived.  The user's verified license baseline for
  2026-11-24 states that LayerDiff 3D and Marigold weights inherit
  Open RAIL++-M / Open RAIL-M.  This project follows the stricter reading and
  does not promise unconditional commercial use.
- **Marigold anime fine-tune**: `24yearsold/seethroughv0.0.1_marigold` has no
  model card and no standalone license metadata.  Its base model
  `prs-eth/marigold-depth-v1-1` is CreativeML Open RAIL++-M; the fine-tune is
  treated as inheriting that license.
- **SAM Body Parsing**: the user's baseline records Apache-2.0.  It is optional
  and is not installed or downloaded by this first release.
- **Qwen-Image-Layered**: Apache-2.0, 20B parameters, roughly 53.7 GB.  It is
  listed for capability comparison only and is deliberately not connected to
  the runtime path.

No model weight, LoRA, VAE, dataset, or generated test asset is committed to
this repository.  See `docs/MODELS.md` for download commands and the exact
expected directory layout.
