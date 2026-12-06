"""Deterministic source-bound vector visualization without inference or network."""
import importlib.util
import json
import math
from pathlib import Path
import py_compile
import struct
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/blender/export_semantic_points.py"


def exporter():
    spec = importlib.util.spec_from_file_location("companion_blender_projection", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def test_projection_separates_incompatible_embedding_spaces():
    module = exporter()
    rows = [
        ("3D printer fabrication", struct.pack("<256f", *([0.1] * 256))),
        ("Family travel airport", struct.pack("<384f", *([0.2] * 384))),
    ]
    first = module.project_vectors(rows, limit=10)
    second = module.project_vectors(rows, limit=10)
    assert first == second
    assert first["all_embedding_count"] == 2
    assert first["plotted_embedding_count"] == 2
    assert [d["dimensions"] for d in first["datasets"]] == [256, 384]
    assert all(d["cross_space_distances_valid"] is False for d in first["datasets"])
    assert {p["theme"] for p in first["points"]} == {"3D printing", "Travel"}
    assert all(len(p["position"]) == 3 and all(map(math.isfinite, p["position"])) for p in first["points"])
    assert not any("asset_id" in p or "vector" in p for p in first["points"])


def test_committed_real_data_snapshot_and_blender_script():
    data = json.loads((ROOT / "docs/showcase/semantic-space-points.json").read_text())
    assert data["schema_version"] == 2
    assert data["all_embedding_count"] == 7253
    assert data["plotted_embedding_count"] == 1600
    assert {x["dimensions"]: x["existing_vector_count"] for x in data["datasets"]} == {256: 7244, 384: 9}
    assert data["points_are_actual_projections"] is True
    assert data["projection_is_pca_or_umap"] is False
    assert sum(data["group_counts"].values()) == 1600
    assert all(set(point) == {"position", "theme", "embedding_dimensions"} for point in data["points"])
    svg = ET.parse(ROOT / "docs/showcase/semantic-space-preview.svg").getroot()
    assert len(svg.findall(".//{http://www.w3.org/2000/svg}circle")) == 1600
    py_compile.compile(str(ROOT / "tools/blender/render_semantic_space.py"), doraise=True)
    py_compile.compile(str(SCRIPT), doraise=True)
