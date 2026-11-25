"""Resolution pass-through, per-mode command whitelists and optional capability honesty.

No real weights, no torch, no subprocess: every assertion is on the argv the
adapter would build or on filesystem probes pointed at temporary directories.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError as PydanticValidationError

from app.adapters.seethrough import MODE_COMMANDS, SeeThroughAdapter
from app.api import JobParams, _requested_capabilities
from app.capabilities import capability_map
from app.config import models_config
from app.errors import CapabilityUnavailable
from app.models_registry import ModelRegistry

RESOLUTIONS = (512, 768, 1024, 1280)


def value_after(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def build(mode: str, resolution: int, **params) -> list[str]:
    base = {"resolution": resolution, "steps": 26, "seed": 11, "depth_resolution": 720}
    base.update(params)
    return SeeThroughAdapter.build_command(
        python_executable="python.exe",
        script=Path(f"inference/scripts/{mode}.py"),
        mode=mode,
        input_path=Path("in.png"),
        out_dir=Path("out"),
        params=base,
        weight_paths={
            "layerdiff": Path("w/layerdiff"),
            "marigold": Path("w/marigold"),
            "nf4_layerdiff": Path("w/layerdiff_nf4"),
            "nf4_marigold": Path("w/marigold_nf4"),
        },
    )


# --------------------------------------------------------------------- schema
@pytest.mark.parametrize("resolution", RESOLUTIONS)
def test_job_params_accept_supported_resolutions(resolution: int) -> None:
    params = JobParams(resolution=resolution, depth_resolution=768)
    assert params.resolution == resolution
    assert params.low_vram_mode == "bf16"
    assert params.tblr_split is True


@pytest.mark.parametrize("resolution", [640, 900, 2048, 4096])
def test_job_params_reject_unsupported_resolutions(resolution: int) -> None:
    with pytest.raises(PydanticValidationError):
        JobParams(resolution=resolution)


# ----------------------------------------------------------- argv pass-through
@pytest.mark.parametrize("mode", ["bf16", "group_offload", "nf4", "blockswap"])
@pytest.mark.parametrize("resolution", [512, 768, 1024, 1280])
def test_resolution_reaches_adapter_argv(mode: str, resolution: int) -> None:
    argv = build(mode, resolution)
    assert value_after(argv, "--resolution") == str(resolution)
    assert value_after(argv, "--resolution_depth") == "720"
    assert value_after(argv, "--seed") == "11"
    assert "--save_to_psd" in argv
    assert "--tblr_split" in argv  # default on


def test_page_options_cover_every_schema_resolution() -> None:
    html = (Path(__file__).resolve().parent.parent / "app" / "static" / "index.html").read_text(encoding="utf-8")
    for resolution in RESOLUTIONS:
        assert f'<option value="{resolution}"' in html


# ---------------------------------------------------------------- TBLR switch
@pytest.mark.parametrize("mode", ["bf16", "group_offload", "nf4", "blockswap"])
def test_tblr_flag_switch(mode: str) -> None:
    on = build(mode, 512, tblr_split=True)
    off = build(mode, 512, tblr_split=False)
    assert "--tblr_split" in on
    assert "--tblr_split" not in off


# --------------------------------------------------- low-VRAM command matrix
def test_bf16_group_offload_flag_is_explicit_only() -> None:
    plain = build("bf16", 1280)
    assert "--group_offload" not in plain
    forced = build("bf16", 1280, group_offload=True)
    assert "--group_offload" in forced


def test_group_offload_mode_always_passes_flag() -> None:
    argv = build("group_offload", 512)
    assert "--group_offload" in argv
    assert value_after(argv, "--inference_steps") == "26"


def test_nf4_command_uses_quantized_contract() -> None:
    argv = build("nf4", 1280)
    assert "--quant_mode" in argv and value_after(argv, "--quant_mode") == "nf4"
    assert value_after(argv, "--num_inference_steps") == "26"
    assert "--inference_steps" not in argv  # quantized script has no such flag
    assert "--group_offload" not in argv  # upstream default is already on
    assert value_after(argv, "--repo_id_layerdiff") == str(Path("w/layerdiff_nf4"))
    assert value_after(argv, "--repo_id_depth") == str(Path("w/marigold_nf4"))


def test_blockswap_command_matches_upstream_contract() -> None:
    argv = build("blockswap", 512)
    assert value_after(argv, "--num_inference_steps") == "26"
    assert "--inference_steps" not in argv
    assert "--repo_id_depth" not in argv  # script hardcodes the depth repo
    assert "--group_offload" not in argv
    assert value_after(argv, "--repo_id_layerdiff") == str(Path("w/layerdiff"))


def test_mode_whitelist_shapes() -> None:
    assert MODE_COMMANDS["bf16"]["steps_flag"] == "--inference_steps"
    for mode in ("nf4", "blockswap"):
        assert MODE_COMMANDS[mode]["steps_flag"] == "--num_inference_steps"
    assert MODE_COMMANDS["nf4"]["repos"] == ("nf4_layerdiff", "nf4_marigold")
    assert MODE_COMMANDS["blockswap"]["repos"] == ("layerdiff",)


# ----------------------------------------------------- optional capability gate
def test_requested_capabilities_mapping() -> None:
    assert _requested_capabilities(JobParams()) == ["tblr_split"]
    assert _requested_capabilities(JobParams(tblr_split=False)) == []
    assert _requested_capabilities(JobParams(low_vram_mode="nf4", tblr_split=False)) == ["nf4"]
    assert _requested_capabilities(JobParams(low_vram_mode="blockswap")) == ["blockswap", "tblr_split"]


def test_adapter_guard_refuses_blocked_optional_path(tmp_path: Path, monkeypatch) -> None:
    registry = make_registry(tmp_path, monkeypatch, lama=False, bnb=False, nf4=False)
    adapter = SeeThroughAdapter(registry)
    with pytest.raises(CapabilityUnavailable) as excinfo:
        adapter._guard_optional_capabilities("bf16", {"tblr_split": True})
    assert excinfo.value.details["blocked"][0]["key"] == "tblr_split"

    adapter._guard_optional_capabilities("bf16", {"tblr_split": False})
    with pytest.raises(CapabilityUnavailable):
        adapter._guard_optional_capabilities("nf4", {"tblr_split": False})


# ---------------------------------------------------------- synthetic engine
def make_engine(
    root: Path,
    *,
    scripts: tuple[str, ...] = ("inference_psd.py",),
    core_weights: bool = True,
    nf4_weights: bool = False,
) -> Path:
    repo = root / "repo"
    (repo / "inference" / "scripts").mkdir(parents=True)
    for name in scripts:
        (repo / "inference" / "scripts" / name).write_text("# stub\n", encoding="utf-8")
    if core_weights:
        for key in ("layerdiff", "marigold"):
            directory = root / f"weights-{key}"
            directory.mkdir()
            (directory / "model_index.json").write_text("{}", encoding="utf-8")
    if nf4_weights:
        for key in ("nf4_layerdiff", "nf4_marigold"):
            directory = root / f"weights-{key}"
            directory.mkdir()
            (directory / "model_index.json").write_text("{}", encoding="utf-8")
    return repo


def point_env(monkeypatch, root: Path, repo: Path, *, lama: Path | None, python_exe: Path) -> None:
    monkeypatch.setenv("LAYERED_SEETHROUGH_HOME", str(repo))
    monkeypatch.setenv("LAYERED_LAYERDIFF_PATH", str(root / "weights-layerdiff"))
    monkeypatch.setenv("LAYERED_MARIGOLD_PATH", str(root / "weights-marigold"))
    monkeypatch.setenv("LAYERED_NF4_LAYERDIFF_PATH", str(root / "weights-nf4_layerdiff"))
    monkeypatch.setenv("LAYERED_NF4_MARIGOLD_PATH", str(root / "weights-nf4_marigold"))
    monkeypatch.setenv("LAYERED_SAM_BODY_PATH", str(root / "weights-sam_body"))
    monkeypatch.setenv("LAYERED_SEETHROUGH_PYTHON", str(python_exe))
    if lama is None:
        monkeypatch.setenv("LAYERED_LAMA_CKPT", str(root / "no-lama.ckpt"))
    else:
        monkeypatch.setenv("LAYERED_LAMA_CKPT", str(lama))


def make_registry(tmp_path: Path, monkeypatch, *, lama: bool, bnb: bool, nf4: bool) -> ModelRegistry:
    root = tmp_path / "engine"
    root.mkdir(parents=True)
    repo = make_engine(root, scripts=("inference_psd.py", "inference_psd_quantized.py", "inference_psd_blockswap.py"), nf4_weights=nf4)
    python_exe = root / "engine-python" / "Scripts" / "python.exe"
    python_exe.parent.mkdir(parents=True)
    if bnb:
        (root / "engine-python" / "Lib" / "site-packages" / "bitsandbytes").mkdir(parents=True)
    lama_path = None
    if lama:
        lama_path = root / "lama_large_512px.ckpt"
        lama_path.write_bytes(b"stub")
    point_env(monkeypatch, root, repo, lama=lama_path, python_exe=python_exe)
    return ModelRegistry(models_config())


def test_optional_capabilities_report_without_flipping_core(tmp_path: Path, monkeypatch) -> None:
    registry = make_registry(tmp_path, monkeypatch, lama=False, bnb=False, nf4=False)

    core = registry.preflight("seethrough")
    assert core["ready"] is True
    assert core["missing"] == []
    assert registry.state("seethrough") == "READY"
    assert "可选能力缺失" in registry.models_payload()["models"][0]["state_reason"]

    caps = capability_map(registry)
    assert caps["tblr_split"]["available"] is False
    assert "lama" in caps["tblr_split"]["reason"].lower()
    assert caps["nf4"]["available"] is False
    nf4_items = {item["item"] for item in caps["nf4"]["missing"]}
    assert "weights.nf4_layerdiff" in nf4_items and "runtime.bitsandbytes" in nf4_items
    assert caps["sam_body"]["available"] is False
    assert any(item["item"] == "weights.sam_body" for item in caps["sam_body"]["missing"])
    assert caps["blockswap"]["available"] is True
    for cap in caps.values():
        assert cap["optional"] is True
        assert cap["real_run_verified"] is False


def test_optional_capabilities_turn_available_with_deps(tmp_path: Path, monkeypatch) -> None:
    registry = make_registry(tmp_path, monkeypatch, lama=True, bnb=True, nf4=True)
    caps = capability_map(registry)

    assert registry.state("seethrough") == "READY"
    assert caps["tblr_split"]["available"] is True
    assert caps["nf4"]["available"] is True
    assert caps["blockswap"]["available"] is True
    assert caps["sam_body"]["available"] is False  # no SAM weight/packages on purpose
    # LaMa presence must not change the core gate either way.
    assert registry.preflight("seethrough")["missing"] == []


def test_optional_missing_items_never_enter_core_missing() -> None:
    registry = ModelRegistry(models_config())  # conftest points all paths at empty dirs
    core = registry.preflight("seethrough")
    assert core["ready"] is False
    core_items = {item["item"] for item in core["missing"]}
    assert core_items <= {"official_repo", "inference_script", "weights.layerdiff", "weights.marigold"}
    caps = {item["key"]: item for item in core["optional"]}
    assert caps["tblr_split"]["available"] is False
    assert "lama" in caps["tblr_split"]["reason"].lower()
    assert not any("lama" in item["item"].lower() for item in core["missing"])


# ------------------------------------------------------------------ API surface
def _png_bytes(width: int = 256, height: int = 256) -> bytes:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGBA", (width, height), (200, 90, 70, 255)).save(buffer, "PNG")
    return buffer.getvalue()


def _upload_source(client) -> str:
    response = client.post(
        "/api/uploads",
        files={"file": ("gate.png", _png_bytes(), "image/png")},
        data={"role": "source"},
    )
    assert response.status_code == 201, response.text
    return response.json()["upload_id"]


class _FakeRegistry:
    def __init__(self, optional: list[dict]):
        self._optional = optional

    def state(self, model_id: str) -> str:
        return "READY"

    def preflight(self, model_id: str) -> dict:
        return {"ready": True, "missing": [], "optional": self._optional}


def _blocked_cap(key: str, label: str) -> dict:
    return {
        "key": key,
        "label": label,
        "optional": True,
        "available": False,
        "state": "BLOCKED",
        "reason": f"{label} 缺少依赖",
        "missing": [{"item": f"{key}.dep", "hint": "stub"}],
        "checked": [],
        "real_run_verified": False,
        "request_flag": None,
    }


def test_api_models_exposes_optional_capabilities(client) -> None:
    models = client.get("/api/models").json()
    seethrough = next(item for item in models["models"] if item["id"] == "seethrough")
    assert seethrough["state"] == "NOT_READY"
    caps = {item["key"]: item for item in seethrough["optional_capabilities"]}
    assert set(caps) == {"tblr_split", "sam_body", "nf4", "blockswap"}
    assert all(item["reason"] for item in caps.values())
    assert all(item["missing"] for item in caps.values())  # conftest has no optional deps
    # Optional gaps are reported here, not folded into the core missing list.
    assert {item["item"] for item in seethrough["missing"]} <= {
        "official_repo", "inference_script", "weights.layerdiff", "weights.marigold",
    }


def test_api_gate_rejects_nf4_when_runtime_blocked(client, monkeypatch) -> None:
    import app.api as api

    monkeypatch.setattr(api, "registry", _FakeRegistry([_blocked_cap("nf4", "NF4 8GB 路径")]))
    upload_id = _upload_source(client)
    response = client.post(
        "/api/jobs",
        json={
            "upload_id": upload_id,
            "mode": "seethrough",
            "params": {"low_vram_mode": "nf4", "tblr_split": False},
        },
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "OPTIONAL_CAPABILITY_UNAVAILABLE"
    assert [item["key"] for item in error["details"]["blocked"]] == ["nf4"]


def test_api_gate_rejects_tblr_when_lama_blocked(client, monkeypatch) -> None:
    import app.api as api

    monkeypatch.setattr(api, "registry", _FakeRegistry([_blocked_cap("tblr_split", "左右细分（TBLR）")]))
    upload_id = _upload_source(client)
    response = client.post(
        "/api/jobs",
        json={"upload_id": upload_id, "mode": "seethrough"},  # tblr_split defaults to True
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "OPTIONAL_CAPABILITY_UNAVAILABLE"
    assert error["details"]["requested"] == ["tblr_split"]

