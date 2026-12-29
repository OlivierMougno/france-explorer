"""Build the metropolitan commune layer from the raw GeoJSON."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from shapely import make_valid
from shapely.geometry import mapping, shape
from shapely.ops import unary_union


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE = PROJECT_ROOT / "data" / "commune" / "raw" / "communes-1000m.geojson"
OUTPUT_DIR = PROJECT_ROOT / "data" / "commune" / "processed"
OUTPUT = OUTPUT_DIR / "communes.geojson"
METADATA = OUTPUT_DIR / "metadata.json"
METROPOLITAN_DEPARTMENTS = frozenset(
    [f"{number:02d}" for number in range(1, 96)] + ["2A", "2B"]
)
OUTPUT_PROPERTIES = ("code", "nom", "departement", "region")


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _polygon_parts(geometry):
    if geometry.geom_type == "Polygon":
        if not geometry.is_empty:
            yield geometry
        return
    if hasattr(geometry, "geoms"):
        for part in geometry.geoms:
            yield from _polygon_parts(part)


def _as_polygonal(geometry, code: str):
    """Return geometry, repair flag and issue; None means no polygonal surface."""
    if geometry.is_empty:
        return None, True, "empty_geometry"

    repaired = not geometry.is_valid or geometry.geom_type not in {"Polygon", "MultiPolygon"}
    if not geometry.is_valid:
        geometry = make_valid(geometry)

    if geometry.geom_type not in {"Polygon", "MultiPolygon"}:
        parts = list(_polygon_parts(geometry))
        if not parts:
            return None, True, "no_polygonal_surface"
        geometry = unary_union(parts)
        repaired = True

    if not geometry.is_valid:
        geometry = make_valid(geometry)
        parts = list(_polygon_parts(geometry))
        if not parts:
            return None, True, "no_polygonal_surface_after_repair"
        geometry = unary_union(parts)
        repaired = True

    if geometry.is_empty or geometry.geom_type not in {"Polygon", "MultiPolygon"}:
        return None, True, "non_polygonal_geometry"
    if not geometry.is_valid:
        raise ValueError(f"Géométrie invalide après réparation pour la commune {code}")
    return geometry, repaired, None


def process_features(features: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Filter, normalize and dissolve arrondissements in an in-memory collection."""
    records: list[dict[str, Any]] = []
    excluded_count = 0
    repaired_codes: set[str] = set()

    for feature in features:
        properties = feature.get("properties") or {}
        department = _text(properties.get("departement"))
        if department not in METROPOLITAN_DEPARTMENTS:
            excluded_count += 1
            continue

        code = _text(properties.get("code"))
        name = _text(properties.get("nom"))
        if not code or not name:
            raise ValueError(f"Commune sans code ou sans nom: {properties}")
        try:
            geometry = shape(feature["geometry"])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Géométrie illisible pour la commune {code}: {error}") from error
        geometry, repaired, issue = _as_polygonal(geometry, code)
        if repaired:
            repaired_codes.add(code)
        records.append({
            "code": code,
            "nom": name,
            "departement": department,
            "region": _text(properties.get("region")),
            "parent_code": _text(properties.get("commune")) or None,
            "geometry": geometry,
            "geometry_issue": issue,
        })

    codes = [record["code"] for record in records]
    duplicate_codes = sorted(code for code, count in Counter(codes).items() if count > 1)
    if duplicate_codes:
        raise ValueError(f"Codes communaux dupliqués: {duplicate_codes}")
    by_code = {record["code"]: record for record in records}

    children_by_parent: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        if record["parent_code"]:
            children_by_parent[record["parent_code"]].append(record)

    dissolved_source_codes: dict[str, list[str]] = {}
    for parent_code, children in children_by_parent.items():
        parent = by_code.get(parent_code)
        if parent is None or parent["parent_code"]:
            raise ValueError(f"Commune parente introuvable pour les arrondissements: {parent_code}")
        geometries = [
            record["geometry"]
            for record in [parent, *children]
            if record["geometry"] is not None
        ]
        if geometries:
            parent["geometry"], repaired, issue = _as_polygonal(
                unary_union(geometries), parent_code,
            )
        else:
            parent["geometry"] = None
            repaired, issue = True, "no_polygonal_surface"
        parent["geometry_issue"] = issue
        if repaired:
            repaired_codes.add(parent_code)
        dissolved_source_codes[parent_code] = [
            parent_code, *(child["code"] for child in children),
        ]

    child_codes = {
        child["code"]
        for children in children_by_parent.values()
        for child in children
    }
    output: list[dict[str, Any]] = []
    geometry_types: Counter[str] = Counter()
    null_geometry_count = 0
    for record in sorted(
        (record for record in records if record["code"] not in child_codes),
        key=lambda record: record["code"],
    ):
        geometry = record["geometry"]
        properties = {key: record[key] for key in OUTPUT_PROPERTIES}
        if geometry is None:
            null_geometry_count += 1
            properties["geometry_status"] = "invalid_or_degenerate_source"
        else:
            geometry_types[geometry.geom_type] += 1
        output.append({
            "type": "Feature",
            "properties": properties,
            "geometry": mapping(geometry) if geometry is not None else None,
        })

    details = {
        "source_feature_count": len(features),
        "excluded_non_metropolitan_count": excluded_count,
        "metropolitan_source_feature_count": len(records),
        "dissolved_arrondissement_count": len(child_codes),
        "dissolved_parent_codes": sorted(children_by_parent),
        "dissolved_source_codes": dissolved_source_codes,
        "output_feature_count": len(output),
        "null_geometry_count": null_geometry_count,
        "geometry_types": dict(sorted(geometry_types.items())),
        "geometry_repairs": sorted(repaired_codes),
        "geometry_issues": [
            {"code": record["code"], "nom": record["nom"], "reason": record["geometry_issue"]}
            for record in records
            if record["geometry_issue"]
        ],
    }
    return output, details


def process_file(source: Path = SOURCE, output_dir: Path = OUTPUT_DIR) -> dict[str, Any]:
    """Read the raw collection and write deterministic processed outputs."""
    raw = source.read_bytes()
    collection = json.loads(raw.decode("utf-8"))
    if collection.get("type") != "FeatureCollection":
        raise ValueError("Le fichier communal source n’est pas un FeatureCollection")
    features = collection.get("features")
    if not isinstance(features, list):
        raise ValueError("Le FeatureCollection communal ne contient pas de liste features")

    output_features, details = process_features(features)
    try:
        source_name = str(source.relative_to(PROJECT_ROOT))
    except ValueError:
        source_name = str(source)
    metadata = {
        "source": source_name,
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "source_crs": "EPSG:4326 (longitude/latitude GeoJSON, à confirmer avec la source)",
        "output_crs": "EPSG:4326",
        "output_properties": list(OUTPUT_PROPERTIES),
        "epci_excluded": True,
        "null_geometry_handling": (
            "Les entités sans surface polygonale sont conservées avec geometry null "
            "et geometry_status=invalid_or_degenerate_source."
        ),
        "territorial_filter": {
            "included_departments": "01 à 95, 2A et 2B",
            "excluded_department_prefixes": ["97", "98", "99"],
        },
        "geometry_note": (
            "Le nom du fichier source suggère des contours généralisés à 1000 m; "
            "la précision officielle détaillée n’a pas été validée."
        ),
        **details,
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "communes.geojson"
    metadata_path = output_dir / "metadata.json"
    output_path.write_text(
        json.dumps(
            {"type": "FeatureCollection", "features": output_features},
            ensure_ascii=False,
            separators=(",", ":"),
        ) + "\n",
        encoding="utf-8",
    )
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return metadata


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR)
    args = parser.parse_args()
    metadata = process_file(args.source, args.output_dir)
    print(json.dumps({
        "source_features": metadata["source_feature_count"],
        "excluded_non_metropolitan": metadata["excluded_non_metropolitan_count"],
        "dissolved_arrondissements": metadata["dissolved_arrondissement_count"],
        "output_features": metadata["output_feature_count"],
        "null_geometries": metadata["null_geometry_count"],
        "geometry_repairs": len(metadata["geometry_repairs"]),
        "output": str(args.output_dir / "communes.geojson"),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
