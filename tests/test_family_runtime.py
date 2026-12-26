import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from family_runtime import load_manifest  # noqa: E402


def test_see_through_runtime_manifest_is_valid():
    manifest = load_manifest(ROOT / "runtimes" / "see-through" / "runtime.json")
    assert manifest.engine == "see-through"
    assert manifest.project == "Layered-Compact"
    assert {item.id for item in manifest.weights} >= {"layerdiff", "marigold"}
    assert "layer_decomposition" in manifest.capabilities
