"""Read-only projection of existing Companion embeddings for Blender.

Uses a deterministic, orthonormal Gaussian random projection from the
stored 256- and 384-dimensional vectors into separate three-dimensional layers. This is NOT PCA or
UMAP and does not claim to preserve all neighborhood relationships.

Output contains projected positions, coarse evidence-derived theme labels,
and counts. It deliberately excludes asset identifiers, source locators,
original media, original descriptions, credentials and raw vectors.
"""
from __future__ import annotations
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import random
import re
import sqlite3
import struct

DIMS = 256
SUPPORTED_DIMS = (256, 384)
SEED = 20261206
GROUP_RULES = (
    ("3D printing", r"\b3d print(?:er|ing)?\b|\badditive manufactur"),
    ("Fabrication", r"\bfabricat|\bmetalwork|\bworkshop\b|\bcnc\b|\bmilling\b"),
    ("Travel", r"\btravel|\bairport\b|\bairplane|\bflight\b|\bhotel\b"),
    ("Sports", r"\bsport|\bfootball\b|\bbasketball\b|\bbaseball\b|\bsoccer\b"),
    ("Food & dining", r"\bfood\b|\bdining\b|\bbreakfast\b|\bcooking\b|\brestaurant\b"),
    ("People & family", r"\bchild(?:ren)?\b|\bfamily\b|\bpeople\b|\bperson\b"),
    ("Vehicles", r"\bcar\b|\bvehicle\b|\btruck\b|\bdriv(?:ing|er)\b"),
    ("Outdoors", r"\boutdoor|\blandscape\b|\bgrass\b|\btrees?\b|\bpark\b"),
    ("Technology", r"\bsoftware\b|\bcomputer\b|\btouchscreen\b|\bphone\b|\bscreen\b"),
    ("Other", r"."),
)


def category(text: str) -> str:
    lowered = text.lower()
    for label, regex in GROUP_RULES:
        if re.search(regex, lowered):
            return label
    return "Other"


def orthonormal_axes(dim: int = DIMS, seed: int = SEED) -> list[list[float]]:
    rng = random.Random(seed)
    axes: list[list[float]] = []
    for _ in range(3):
        vector = [rng.gauss(0.0, 1.0) for _ in range(dim)]
        for previous in axes:
            dot = sum(a * b for a, b in zip(vector, previous))
            vector = [a - dot * b for a, b in zip(vector, previous)]
        norm = math.sqrt(sum(x * x for x in vector))
        if norm <= 1e-12:
            raise ValueError("Could not construct independent projection axes")
        axes.append([x / norm for x in vector])
    return axes


def project_vectors(rows: list[tuple[str, bytes]], *, limit: int = 1600, seed: int = SEED) -> dict:
    """Project each dimensionally distinct embedding space independently.

    The two spaces cannot be compared using a shared distance measure, so they
    are deliberately separated in the output composition.
    """
    grouped: dict[int, list[dict]] = {dimension: [] for dimension in SUPPORTED_DIMS}
    axes_cache: dict[int, list[list[float]]] = {}
    for text, vector_blob in rows:
        if not isinstance(vector_blob, bytes) or len(vector_blob) % 4:
            continue
        dimension = len(vector_blob) // 4
        if dimension not in SUPPORTED_DIMS:
            continue
        values = struct.unpack("<" + "f" * dimension, vector_blob)
        if not all(math.isfinite(x) for x in values):
            continue
        axes = axes_cache.setdefault(dimension, orthonormal_axes(dim=dimension, seed=seed + dimension))
        coords = [sum(a * b for a, b in zip(axis, values)) for axis in axes]
        grouped[dimension].append({"xyz": coords, "theme": category(text)})
    # Retain every small secondary-space point and reserve the remaining
    # budget for an unbiased reproducible sample from the dominant space.
    small_count = min(len(grouped[384]), limit // 5)
    quotas = {256: max(0, limit - small_count), 384: small_count}
    sampled: dict[int, list[dict]] = {}
    for dimension, candidates in grouped.items():
        quota = min(quotas[dimension], len(candidates))
        indices = sorted(random.Random(seed + dimension).sample(range(len(candidates)), k=quota))
        sampled[dimension] = [candidates[i] for i in indices]
    points = []
    group_counts = Counter()
    datasets = []
    for dimension, records in sampled.items():
        magnitudes = sorted(max(abs(value) for value in item["xyz"]) for item in records)
        upper = magnitudes[min(len(magnitudes) - 1, int(0.98 * len(magnitudes)))] if magnitudes else 1.0
        scale = 8.0 / max(upper, 1e-9)
        x_offset = -13.0 if dimension == 256 else 15.0
        for item in records:
            coords = [max(-11, min(11, value * scale)) for value in item["xyz"]]
            coords[0] += x_offset
            points.append({
                "position": [round(v, 5) for v in coords],
                "theme": item["theme"],
                "embedding_dimensions": dimension,
            })
            group_counts[item["theme"]] += 1
        datasets.append({
            "dimensions": dimension,
            "existing_vector_count": len(grouped[dimension]),
            "plotted_vector_count": len(records),
            "x_offset": x_offset,
            "cross_space_distances_valid": False,
        })
    return {
        "schema_version": 2,
        "source": "BlackBox Companion persisted current-revision L3 retrieval embeddings",
        "projection": "Separate seeded orthonormal Gaussian projections of 256D and 384D float32 vectors",
        "projection_is_pca_or_umap": False,
        "all_embedding_count": sum(map(len, grouped.values())),
        "plotted_embedding_count": len(points),
        "seed": seed,
        "points_are_actual_projections": True,
        "theme_labels_are_coarse_inferences": True,
        "original_media_included": False,
        "original_descriptions_included": False,
        "datasets": datasets,
        "group_counts": dict(sorted(group_counts.items())),
        "points": points,
    }


def export(db_path: Path, output: Path, limit: int = 1600) -> dict:
    source = db_path.resolve(strict=True).as_uri() + "?mode=ro"
    with sqlite3.connect(source, uri=True) as db:
        rows = db.execute(
            """SELECT json_extract(r.payload,'$.value'), r.vector
               FROM retrieval_records r
               JOIN media_assets m ON m.id=r.asset_id AND m.revision=r.revision
               WHERE r.level='L3' AND r.vector IS NOT NULL
               AND json_type(r.payload,'$.value')='text'
               ORDER BY r.rowid"""
        ).fetchall()
    result = project_vectors(rows, limit=limit)
    result["exported_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, separators=(",", ":"), ensure_ascii=False) + "\n")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--limit", type=int, default=1600)
    args = parser.parse_args()
    if not 1 <= args.limit <= 10000:
        parser.error("--limit must be between 1 and 10000")
    result = export(args.db, args.output, args.limit)
    print(f"{result['plotted_embedding_count']} projected points from "
          f"{result['all_embedding_count']} existing vectors from independent 256D/384D spaces -> {args.output}")


if __name__ == "__main__":
    main()
