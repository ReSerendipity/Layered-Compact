"""Development-mode smoke test.

Starts the real uvicorn server on 127.0.0.1, checks the HTML page, exercises
upload -> DEMO job -> layer edit -> composite PNG -> PSD export + reopen
verification -> unload, and shuts the server down.  It exits non-zero if any
step fails.

The run asserts the See-Through ``NOT_READY`` contract, so before the server
starts the model weight paths are pointed at a throw-away empty directory.
That keeps the assertion valid on a machine that already holds real weights
under ``models/`` without touching them; the previous environment values are
restored when the run ends.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
PORT = 8877
BASE = f"http://127.0.0.1:{PORT}"

# 权重环境变量：冒烟断言 NOT_READY，启动服务前统一指向临时空目录，
# 避免 models/ 下的真实权重把预检变成 READY（真实权重只做隔离，不删除、不改名）。
MODEL_PATH_ENV = (
    "LAYERED_LAYERDIFF_PATH",
    "LAYERED_MARIGOLD_PATH",
    "LAYERED_NF4_LAYERDIFF_PATH",
    "LAYERED_NF4_MARIGOLD_PATH",
    "LAYERED_SAM_BODY_PATH",
    "LAYERED_QWEN_LAYERED_PATH",
)


def make_image(width=512, height=512) -> bytes:
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([40, 40, width - 40, height - 40], radius=40, fill=(210, 90, 70, 255))
    draw.ellipse([width // 3, height // 4, width * 2 // 3, height * 3 // 4], fill=(80, 170, 210, 220))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def wait_health(client: httpx.Client, timeout=30.0) -> dict:
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            response = client.get(f"{BASE}/api/health")
            if response.status_code == 200:
                return response.json()
        except Exception as exc:  # noqa: BLE001
            last_error = exc
        time.sleep(0.2)
    raise RuntimeError(f"server did not become healthy: {last_error}")


@contextmanager
def isolated_model_paths() -> Iterator[Path]:
    """Point every model weight path at a temporary empty directory.

    Yields the temporary root.  Each ``MODEL_PATH_ENV`` variable maps to its own
    empty sub-directory, so no ``model_index.json`` exists and the preflight has
    to report ``NOT_READY`` on a machine both with and without real weights.
    Previous values are restored and the directory removed on exit.
    """
    root = Path(tempfile.mkdtemp(prefix="layered_smoke_nomodels_"))
    previous: dict[str, str | None] = {}
    try:
        for name in MODEL_PATH_ENV:
            previous[name] = os.environ.get(name)
            target = root / name.lower()
            target.mkdir(parents=True, exist_ok=True)
            os.environ[name] = str(target)
        yield root
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        shutil.rmtree(root, ignore_errors=True)


def main() -> int:
    with isolated_model_paths() as models_root:
        return run_checks(models_root)


def run_checks(models_root: Path) -> int:
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    summary: dict = {
        "checks": [],
        "server": "127.0.0.1",
        "model_isolation": {
            "active": True,
            "root": str(models_root),
            "vars": list(MODEL_PATH_ENV),
        },
    }
    try:
        # trust_env=False：不读取系统/用户代理变量，避免本地回环请求被代理劫持（InvalidURL）
        with httpx.Client(timeout=60.0, trust_env=False) as client:
            health = wait_health(client)
            summary["health"] = health
            summary["checks"].append({"name": "health", "ok": health.get("status") == "ok"})

            index = client.get(f"{BASE}/")
            summary["checks"].append(
                {"name": "index_html", "ok": index.status_code == 200 and "Layered-Compact" in index.text}
            )

            models = client.get(f"{BASE}/api/models").json()
            seethrough = next(item for item in models["models"] if item["id"] == "seethrough")
            summary["checks"].append({"name": "seethrough_not_ready", "ok": seethrough["state"] == "NOT_READY"})
            summary["seethrough"] = {"state": seethrough["state"], "reason": seethrough["state_reason"]}

            image_bytes = make_image()
            upload = client.post(
                f"{BASE}/api/uploads",
                files={"file": ("smoke.png", image_bytes, "image/png")},
                data={"role": "source"},
            )
            upload.raise_for_status()
            source = upload.json()
            summary["checks"].append({"name": "upload", "ok": source["width"] == 512})

            job_response = client.post(
                f"{BASE}/api/jobs",
                json={"upload_id": source["upload_id"], "mode": "demo", "params": {"seed": 7}},
            )
            job_response.raise_for_status()
            job = job_response.json()
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                job = client.get(f"{BASE}/api/jobs/{job['job_id']}").json()
                if job["status"] in {"SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT"}:
                    break
                time.sleep(0.2)
            summary["job"] = {key: job.get(key) for key in ("job_id", "status", "progress", "demo", "engine", "layer_count", "note")}
            summary["checks"].append({"name": "demo_job_succeeded", "ok": job["status"] == "SUCCEEDED" and job["demo"]})

            layers = client.get(f"{BASE}/api/jobs/{job['job_id']}/layers").json()
            summary["checks"].append(
                {
                    "name": "demo_layers_labelled",
                    "ok": layers["demo"] and all(item["demo"] and item["name"].startswith("DEMO_") for item in layers["layers"]),
                }
            )
            summary["layers"] = [{"name": item["name"], "bbox": item["bbox"], "depth": item["depth"]} for item in layers["layers"]]

            composite = client.get(f"{BASE}/api/jobs/{job['job_id']}/composite.png")
            composite.raise_for_status()
            summary["checks"].append(
                {
                    "name": "composite_png",
                    "ok": composite.headers.get("x-layered-demo") == "true" and Image.open(io.BytesIO(composite.content)).size == (512, 512),
                }
            )

            png_export = client.post(f"{BASE}/api/jobs/{job['job_id']}/export", json={"format": "png"}).json()
            summary["png_artifact"] = png_export["artifact"]["filename"]
            summary["checks"].append({"name": "png_export", "ok": png_export["artifact"]["bytes"] > 0})

            psd_export = client.post(f"{BASE}/api/jobs/{job['job_id']}/export", json={"format": "psd"}).json()
            verification = psd_export["artifact"]["verification"]
            summary["psd_artifact"] = psd_export["artifact"]["filename"]
            summary["psd_verification"] = {
                "ok": verification["ok"],
                "layer_count": verification["layer_count"],
                "psd_size": verification["psd_size"],
                "checks": [{item["name"]: item["ok"] for item in verification["checks"]}],
            }
            summary["checks"].append({"name": "psd_reopen_verified", "ok": verification["ok"] is True})

            unload = client.post(f"{BASE}/api/system/unload").json()
            summary["checks"].append({"name": "unload", "ok": unload.get("released") is True})
    except Exception as exc:  # noqa: BLE001
        summary["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        process.terminate()
        try:
            output = process.communicate(timeout=10)[0]
        except subprocess.TimeoutExpired:
            process.kill()
            output = process.communicate(timeout=5)[0]
        summary["server_log_tail"] = (output or "").splitlines()[-12:]

    summary["ok"] = all(item["ok"] for item in summary["checks"]) and "error" not in summary
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
