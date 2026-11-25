"""Layered-Compact 浏览器真实链路验收脚本。

阶段 A（--prepare-only）只验证 NOT_READY 页面语义，不触发真实拆层；
真实阶段通过页面控件上传、真实拆层、导出 PSD 并 reopen 校验。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

PROJECT = "Layered-Compact"
DEFAULT_PORT = 8875
VIEWPORT = {"width": 1440, "height": 1000}
SUPPORTED_RESOLUTIONS = (512, 768, 1024, 1280)

# 非 512 档位没有本项目实测数据；门槛写死并标注依据，缺档位直接退出 2。
VRAM_REQUIREMENTS_GB = {
    512: {"gb": 10.5, "basis": "本项目实测峰值 10.4GiB（512 / group_offload）"},
    768: {"gb": 11.5, "basis": "未实测；512 实测峰值 + 约 10% 余量（估算）"},
    1024: {"gb": 14.0, "basis": "未实测；按官方 @1280 12–16GiB 的下界（估算）"},
    1280: {"gb": 16.0, "basis": "官方声明 bf16 @1280 12–16GiB 的上界"},
}


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Layered-Compact 浏览器验收（--prepare-only 只验证 NOT_READY 语义）"
    )
    parser.add_argument("--base-url", default=f"http://127.0.0.1:{DEFAULT_PORT}")
    parser.add_argument("--input", default="results/real-20261125-092906/input_test_image.png")
    parser.add_argument("--output-dir", default=None)
    parser.add_argument("--timeout", type=float, default=1800.0, help="秒；默认 1800")
    parser.add_argument(
        "--resolution",
        type=int,
        default=512,
        choices=list(SUPPORTED_RESOLUTIONS),
        help="真实阶段的分辨率；默认 512（已实测档），非 512 需通过显存门槛",
    )
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="只验证页面状态、文件输入与按钮禁用语义，禁止触发真实任务",
    )
    return parser.parse_args(argv)


def gpu_memory() -> dict | None:
    """Read the first GPU's total/free VRAM through nvidia-smi (MiB -> GiB)."""
    try:
        output = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.total,memory.free", "--format=csv,noheader,nounits"],
            text=True,
            timeout=30,
        )
    except FileNotFoundError:
        return None
    except (OSError, subprocess.SubprocessError):
        return None
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if not lines:
        return None
    parts = [part.strip() for part in lines[0].split(",")]
    if len(parts) < 2:
        return None
    try:
        total_mib, free_mib = int(float(parts[0])), int(float(parts[1]))
    except ValueError:
        return None
    return {
        "total_mib": total_mib,
        "free_mib": free_mib,
        "total_gb": round(total_mib / 1024.0, 2),
        "free_gb": round(free_mib / 1024.0, 2),
    }


def check_vram_gate(resolution: int, memory: dict | None) -> dict:
    requirement = VRAM_REQUIREMENTS_GB[resolution]
    required_gb = float(requirement["gb"])
    if memory is None:
        return {
            "ok": False,
            "resolution": resolution,
            "required_gb": required_gb,
            "basis": requirement["basis"],
            "reason": "nvidia-smi 不可用，无法确认显存档位",
        }
    ok = memory["total_gb"] >= required_gb and memory["free_gb"] >= required_gb
    reason = ""
    if not ok:
        reason = (
            f"{resolution} 档位要求 ≥{required_gb}GiB（{requirement['basis']}），"
            f"当前 total={memory['total_gb']}GiB free={memory['free_gb']}GiB"
        )
    return {
        "ok": ok,
        "resolution": resolution,
        "required_gb": required_gb,
        "basis": requirement["basis"],
        "memory": memory,
        "reason": reason,
    }


def write_json(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def validate_screenshot(path: Path, viewport: dict) -> dict:
    from PIL import Image, ImageStat

    image = Image.open(path).convert("RGB")
    stat = ImageStat.Stat(image)
    stddev = sum(stat.stddev) / 3.0
    ok = image.size == (viewport["width"], viewport["height"]) and stddev > 3.0
    return {"file": path.name, "size": list(image.size), "stddev": round(stddev, 2), "ok": ok}


def validate_psd(path: Path) -> dict:
    data = path.read_bytes()
    header_ok = data[:4] == b"8BPS"
    result = {"header_ok": header_ok, "bytes": len(data), "layer_count": None, "ok": False}
    try:
        from psd_tools import PSDImage

        psd = PSDImage.open(str(path))
        result["layer_count"] = len(list(psd))
        result["canvas"] = [psd.width, psd.height]
        result["ok"] = header_ok and result["layer_count"] > 1 and psd.width > 0 and psd.height > 0
    except Exception as exc:  # noqa: BLE001
        result["reopen_error"] = f"{type(exc).__name__}: {exc}"
    return result


def main(argv=None) -> int:
    args = parse_args(argv)
    base = args.base_url.rstrip("/")
    parsed_base = urlparse(base)
    port = parsed_base.port

    input_path = Path(args.input).expanduser().resolve()
    if not input_path.is_file():
        print(f"[blocked] 样本不存在：{input_path}", file=sys.stderr)
        return 2

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    prefix = "browser-prep" if args.prepare_only else "browser-real"
    out_dir = Path(args.output_dir) if args.output_dir else Path("results") / f"{prefix}-{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # noqa: BLE001
        print(f"[blocked] Playwright 不可用：{exc}", file=sys.stderr)
        return 2

    started = now_iso()
    t0 = time.time()
    checks = {
        "status_ready": False,
        "status_not_ready": False,
        "model_list_loaded": False,
        "notready_visible": False,
        "source_upload_preview": False,
        "resolution_512_available": False,
        "default_resolution_preserved": False,
        "resolution_option_present": False,
        "resolution_value_sent": False,
        "runreal_disabled_in_not_ready": False,
        "no_job_created": False,
        "no_third_party_requests": False,
        "screenshots_valid": False,
        "real_job_started": False,
        "terminal_success": False,
        "result_visible": False,
        "download_nonempty": False,
        "artifact_valid": False,
        "no_demo": False,
    }
    console_lines: list[str] = []
    page_errors: list[str] = []
    network: list[dict] = []
    job_requests: list[dict] = []
    screenshots: list[dict] = []
    artifacts: dict = {}
    status_payload: dict = {}
    resolution_trace: dict = {"expected": args.resolution, "options": [], "default": None, "sent": None, "vram_gate": None}
    error_msg = ""

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="msedge", headless=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[blocked] 无法启动系统 Edge：{exc}", file=sys.stderr)
            return 2

        ctx = browser.new_context(viewport=VIEWPORT, accept_downloads=True, locale="zh-CN")
        page = ctx.new_page()
        page.on("console", lambda m: console_lines.append(f"[{m.type}] {m.text}"))
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.on("response", lambda r: network.append(
            {"method": r.request.method, "url": r.url, "status": r.status,
             "resource_type": r.request.resource_type}
        ))

        def capture_job_request(req) -> None:
            if req.method != "POST" or "/api/jobs" not in req.url:
                return
            try:
                body = req.post_data_json or {}
            except Exception:  # noqa: BLE001
                body = {}
            job_requests.append(body if isinstance(body, dict) else {})

        page.on("request", capture_job_request)

        def same_origin(url: str) -> bool:
            p = urlparse(url)
            if p.scheme not in ("http", "https"):
                return True
            return (p.hostname in ("127.0.0.1", "localhost", "::1")) and p.port == port

        def shot(name: str) -> None:
            path = out_dir / name
            page.screenshot(path=str(path), full_page=False)
            screenshots.append(validate_screenshot(path, VIEWPORT))

        try:
            resp = ctx.request.get(f"{base}/api/models", timeout=30_000)
            status_payload = resp.json()
        except Exception as exc:  # noqa: BLE001
            print(f"[blocked] 状态端点不可用：{exc}", file=sys.stderr)
            browser.close()
            return 2

        seethrough = next(
            (m for m in status_payload.get("models", []) if m.get("id") == "seethrough"), {}
        )
        ready = seethrough.get("state") == "READY"
        checks["status_ready"] = ready
        checks["status_not_ready"] = not ready

        if args.prepare_only and ready:
            error_msg = "准备阶段要求 NOT_READY 开发模式，但 /api/models 的 See-Through 为 READY"
        if not args.prepare_only and not ready:
            print("[blocked] 真实阶段要求 See-Through READY，当前非 READY", file=sys.stderr)
            browser.close()
            return 2

        if not args.prepare_only:
            gate = check_vram_gate(args.resolution, gpu_memory())
            resolution_trace["vram_gate"] = gate
            if not gate["ok"]:
                if args.resolution == 512:
                    print(f"[warn] 512 显存门槛未满足：{gate['reason']}；继续按既有实测行为", file=sys.stderr)
                else:
                    print(f"[blocked] {args.resolution} 档位显存不足：{gate['reason']}", file=sys.stderr)
                    ctx.close()
                    browser.close()
                    return 2

        page.goto(base + "/", wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_function(
            "document.querySelectorAll('#modelList .model-card').length >= 1",
            timeout=30_000,
        )
        layout = page.evaluate(
            "(() => { const m = document.querySelector('main'); const r = m ? m.getBoundingClientRect() : null;"
            " return { title: document.title, scrollWidth: document.documentElement.scrollWidth,"
            " innerWidth: window.innerWidth, mainWidth: r ? r.width : 0, mainHeight: r ? r.height : 0,"
            " mainRight: r ? r.right : 0 }; })()"
        )
        model_text = page.locator("#modelList").inner_text()
        checks["model_list_loaded"] = "See-Through" in model_text
        checks["notready_visible"] = "NOT_READY" in model_text
        checks["no_demo"] = page.evaluate(
            "document.getElementById('demoBanner').classList.contains('hidden')"
        )

        resolution_options = page.locator("#resolution option").evaluate_all(
            "(els) => els.map((el) => el.value)"
        )
        resolution_trace.update(
            {
                "options": resolution_options,
                "default": page.input_value("#resolution"),
                "sent": None,
            }
        )
        checks["resolution_512_available"] = "512" in resolution_options
        checks["resolution_option_present"] = str(args.resolution) in resolution_options
        checks["default_resolution_preserved"] = resolution_trace["default"] == "1280"

        no_overflow = layout["scrollWidth"] <= layout["innerWidth"] + 1
        main_ok = layout["mainWidth"] > 0 and layout["mainHeight"] > 0 and layout["mainRight"] <= layout["innerWidth"] + 1

        shot("01-notready.png" if args.prepare_only else "01-ready.png")

        page.set_input_files("#sourceInput", str(input_path))
        page.wait_for_function(
            "(() => { const m = document.getElementById('sourceMeta').textContent || '';"
            " return m.indexOf('×') !== -1; })()",
            timeout=30_000,
        )
        preview_visible = page.evaluate("!document.getElementById('sourcePreview').classList.contains('hidden')")
        source_meta = page.locator("#sourceMeta").inner_text()
        checks["source_upload_preview"] = preview_visible and "×" in source_meta

        if args.prepare_only:
            checks["runreal_disabled_in_not_ready"] = page.locator("#runRealBtn").is_disabled()
            shot("02-preview-notready.png")
            page.locator("#runRealBtn").scroll_into_view_if_needed()
            shot("03-buttons-notready.png")
            posts = [n for n in network if n["method"] == "POST" and "/api/jobs" in n["url"]]
            job_panel_visible = page.evaluate(
                "!document.getElementById('jobPanel').classList.contains('hidden')"
            )
            checks["no_job_created"] = not posts and not job_panel_visible
        else:
            if not checks["resolution_option_present"]:
                print(f"[blocked] #resolution 缺少 {args.resolution} 档位：{resolution_options}", file=sys.stderr)
                ctx.close()
                browser.close()
                return 2
            page.select_option("#resolution", str(args.resolution))
            if page.input_value("#resolution") != str(args.resolution):
                print(f"[blocked] #resolution 未能选中 {args.resolution}；真实阶段拒绝继续", file=sys.stderr)
                ctx.close()
                browser.close()
                return 2
            page.select_option("#lowVramMode", "group_offload")
            if page.locator("#tblrSplit").is_checked():
                page.uncheck("#tblrSplit")
            page.click("#runRealBtn")
            checks["real_job_started"] = True
            page.wait_for_function(
                "!document.getElementById('jobPanel').classList.contains('hidden')",
                timeout=30_000,
            )
            deadline = time.time() + 30.0
            while not job_requests and time.time() < deadline:
                page.wait_for_timeout(200)
            sent = (job_requests[-1].get("params") or {}).get("resolution") if job_requests else None
            resolution_trace["sent"] = sent
            checks["resolution_value_sent"] = sent == args.resolution
            if not checks["resolution_value_sent"]:
                error_msg = f"任务请求未携带 {args.resolution}（实际 {sent!r}），拒绝以其他档位冒充验收"
            shot("02-progress.png")
            page.wait_for_function(
                "document.getElementById('jobStatus').textContent === '已完成'",
                timeout=int(args.timeout * 1000),
            )
            checks["terminal_success"] = True
            page.wait_for_function(
                "document.querySelectorAll('#layerList .layer-row').length > 1",
                timeout=120_000,
            )
            layer_count = page.locator("#layerList .layer-row").count()
            layer_names = page.locator("#layerList .layer-name-input").evaluate_all(
                "(els) => els.map((e) => e.value)"
            )
            checks["result_visible"] = layer_count > 1
            checks["no_demo"] = checks["no_demo"] and all(
                not str(name).startswith("DEMO") for name in layer_names
            )
            shot("03-layers.png")
            page.click("#exportPsd")
            page.wait_for_selector("#exportResult a[download]", timeout=120_000)
            with page.expect_download(timeout=120_000) as download_info:
                page.click("#exportResult a[download]")
            download = download_info.value
            target = out_dir / (download.suggested_filename or "layers.psd")
            download.save_as(str(target))
            size = target.stat().st_size
            checks["download_nonempty"] = size > 0
            psd = validate_psd(target)
            artifacts = {"file": target.name, "bytes": size, "sha256": sha256_file(target),
                         "layers": layer_count, "names": layer_names, "psd": psd}
            checks["artifact_valid"] = psd["ok"]
            if not psd["ok"]:
                error_msg = error_msg or f"PSD 校验失败：{psd}"

        third_party = [n for n in network if not same_origin(n["url"])]
        checks["no_third_party_requests"] = not third_party
        checks["screenshots_valid"] = all(s["ok"] for s in screenshots) and bool(screenshots)
        if not no_overflow:
            error_msg = error_msg or "页面存在横向溢出，截图右缘可能被裁切"
        if not main_ok:
            error_msg = error_msg or "页面主体不可见"

        ctx.close()
        browser.close()

    if args.prepare_only:
        required = ["status_not_ready", "model_list_loaded", "notready_visible",
                    "source_upload_preview", "runreal_disabled_in_not_ready", "no_job_created",
                    "resolution_512_available", "default_resolution_preserved"]
    else:
        required = ["status_ready", "no_demo", "source_upload_preview", "real_job_started",
                    "resolution_option_present", "resolution_value_sent",
                    "terminal_success", "result_visible", "download_nonempty", "artifact_valid"]
    ok = (error_msg == "" and all(checks[k] for k in required)
          and checks["screenshots_valid"] and checks["no_third_party_requests"])

    finished = now_iso()
    acceptance = {
        "project": PROJECT,
        "base_url": base,
        "started_at": started,
        "finished_at": finished,
        "prepare_only": bool(args.prepare_only),
        "browser": {"channel": "msedge", "headless": True, "viewport": VIEWPORT},
        "input": {"path": str(input_path), "bytes": input_path.stat().st_size,
                  "sha256": sha256_file(input_path)},
        "checks": checks,
        "resolution": resolution_trace,
        "vram_gate": resolution_trace.get("vram_gate"),
        "artifacts": artifacts,
        "screenshots": screenshots,
        "service_log": "见 console.log 与服务端日志",
        "ok": ok,
        "error": error_msg,
    }
    metrics = {
        "project": PROJECT,
        "mode": "prepare-only" if args.prepare_only else "real",
        "base_url": base,
        "port": port,
        "duration_s": round(time.time() - t0, 2),
        "status_payload": status_payload,
        "layout": layout,
        "resolution": resolution_trace,
        "vram_gate": resolution_trace.get("vram_gate"),
        "requests": len(network),
        "third_party_requests": len(third_party),
        "exit_code": 0 if ok else 1,
    }
    write_json(out_dir / "acceptance.json", acceptance)
    write_json(out_dir / "metrics.json", metrics)
    write_json(out_dir / "network.json", network)
    (out_dir / "console.log").write_text("\n".join(console_lines), encoding="utf-8")
    (out_dir / "pageerror.log").write_text("\n".join(page_errors), encoding="utf-8")

    print(f"[{PROJECT}] {'OK' if ok else 'FAIL'} -> {out_dir}")
    for key, value in checks.items():
        print(f"  {key}: {value}")
    if error_msg:
        print(f"  error: {error_msg}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
