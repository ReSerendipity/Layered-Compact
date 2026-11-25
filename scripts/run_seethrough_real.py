"""Real See-Through inference harness with metrics capture.

Runs the upstream ``inference/scripts/inference_psd.py`` unchanged (in-process
via runpy) against the locally downloaded weights, and records phase timings,
peak GPU memory (torch allocator + nvidia-smi sampling) and the exact CLI
arguments into ``metrics.json``.

This adds measurement only; no model or pipeline logic is modified.
"""

import argparse
import json
import os
import runpy
import subprocess
import sys
import threading
import time

import torch


def _gpu_sample(stop, out):
    while not stop.is_set():
        try:
            r = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=10,
            )
            out.append(int(r.stdout.strip().splitlines()[0]))
        except Exception:  # noqa: BLE001 - sampling must never break the run
            pass
        time.sleep(0.5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--srcp", required=True)
    ap.add_argument("--save_dir", required=True)
    ap.add_argument("--resolution", type=int, default=512)
    ap.add_argument("--resolution_depth", type=int, default=768)
    ap.add_argument("--steps", type=int, default=30)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--layerdiff_dir", default="")
    ap.add_argument("--depth_dir", default="")
    ap.add_argument("--metrics_out", default="")
    a = ap.parse_args()

    srcp = os.path.abspath(a.srcp)
    save_dir = os.path.abspath(a.save_dir)
    metrics_out = os.path.abspath(a.metrics_out or os.path.join(save_dir, "metrics.json"))
    layerdiff_dir = os.path.abspath(a.layerdiff_dir) if a.layerdiff_dir else ""
    depth_dir = os.path.abspath(a.depth_dir) if a.depth_dir else ""
    for label, p in (("layerdiff", layerdiff_dir), ("depth", depth_dir)):
        if p and not os.path.isdir(p):
            sys.exit(f"{label} weights dir missing: {p}")

    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    upstream = os.path.join(root, "external", "see-through")
    common = os.path.join(upstream, "common")
    script = os.path.join(upstream, "inference", "scripts", "inference_psd.py")
    if not os.path.isfile(script):
        sys.exit(f"upstream script missing: {script}")

    os.chdir(common)
    sys.path.insert(0, common)

    import utils.inference_utils as iu  # noqa: E402

    timings = {}
    phases = ("apply_layerdiff", "apply_marigold", "further_extr")
    for name in phases:
        orig = getattr(iu, name)

        def make(fn, phase):
            def wrapper(*args, **kwargs):
                t0 = time.time()
                try:
                    return fn(*args, **kwargs)
                finally:
                    timings[phase] = round(time.time() - t0, 3)
                    print(f"[metrics] phase {phase}: {timings[phase]}s", flush=True)
            return wrapper

        setattr(iu, name, make(orig, name))

    gpu_used = []
    stop = threading.Event()
    sampler = threading.Thread(target=_gpu_sample, args=(stop, gpu_used), daemon=True)
    sampler.start()

    argv = [
        "inference_psd.py",
        "--srcp", srcp,
        "--save_dir", save_dir,
        "--resolution", str(a.resolution),
        "--resolution_depth", str(a.resolution_depth),
        "--inference_steps", str(a.steps),
        "--seed", str(a.seed),
        "--save_to_psd",
        "--group_offload",
    ]
    if layerdiff_dir:
        argv += ["--repo_id_layerdiff", layerdiff_dir]
    if depth_dir:
        argv += ["--repo_id_depth", depth_dir]
    sys.argv = argv

    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()
    t0 = time.time()
    code = 0
    err = None
    try:
        runpy.run_path(script, run_name="__main__")
    except SystemExit as e:  # upstream/argparse exit
        code = int(e.code or 0)
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        err = repr(e)
        code = 1
    elapsed = round(time.time() - t0, 3)
    stop.set()
    sampler.join(timeout=5)

    metrics = {
        "command": ["python"] + argv[1:],
        "cwd": common,
        "argv": argv[1:],
        "weights": {"layerdiff3d": layerdiff_dir or "hub", "marigold": depth_dir or "hub"},
        "resolution": a.resolution,
        "resolution_depth": a.resolution_depth,
        "inference_steps": a.steps,
        "seed": a.seed,
        "group_offload": True,
        "elapsed_s": elapsed,
        "phase_seconds": timings,
        "peak_gpu_used_mib_sampled": max(gpu_used) if gpu_used else None,
        "gpu_samples": len(gpu_used),
        "torch_version": torch.__version__,
        "cuda_available": torch.cuda.is_available(),
        "device_name": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
        "torch_peak_allocated_mib": round(torch.cuda.max_memory_allocated() / 2**20, 1) if torch.cuda.is_available() else None,
        "torch_peak_reserved_mib": round(torch.cuda.max_memory_reserved() / 2**20, 1) if torch.cuda.is_available() else None,
        "exit_code": code,
        "error": err,
    }
    out = metrics_out
    with open(out, "w", encoding="utf-8") as f:
        json.dump(metrics, f, indent=2, ensure_ascii=False)
    print("[metrics] " + json.dumps(metrics, ensure_ascii=False))
    sys.exit(code)


if __name__ == "__main__":
    main()
