"""Cached spatial access to the processed metropolitan commune layer."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any

from pyproj import Transformer
from shapely import make_valid, transform as transform_geometry
from shapely.geometry import Point, shape
from shapely.ops import unary_union
from shapely.strtree import STRtree


PROJECT_ROOT = Path(__file__).resolve().parents[1]
COMMUNES = PROJECT_ROOT / "data" / "commune" / "processed" / "communes.geojson"
_TO_L93 = Transformer.from_crs("EPSG:4326", "EPSG:2154", always_xy=True)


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


def _repair_projected(geometry, code: str):
    if geometry.is_empty:
        raise ValueError(f"Géométrie projetée vide pour la commune {code}")
    if not geometry.is_valid:
        geometry = make_valid(geometry)
    if geometry.geom_type not in {"Polygon", "MultiPolygon"}:
        parts = list(_polygon_parts(geometry))
        if not parts:
            raise ValueError(f"Aucune surface projetée pour la commune {code}")
        geometry = unary_union(parts)
    if not geometry.is_valid:
        geometry = make_valid(geometry)
        parts = list(_polygon_parts(geometry))
        if not parts:
            raise ValueError(f"Aucune surface projetée après réparation pour {code}")
        geometry = unary_union(parts)
    if geometry.geom_type not in {"Polygon", "MultiPolygon"} or not geometry.is_valid:
        raise ValueError(f"Géométrie projetée invalide pour la commune {code}")
    return geometry


@dataclass(frozen=True)
class CommuneIndex:
    """Commune features plus a metric STRtree aligned through feature_indices."""

    features: tuple[dict[str, Any], ...]
    geometries: tuple[Any, ...]
    feature_indices: tuple[int, ...]
    tree: STRtree
    codes: tuple[str, ...]
    by_code: dict[str, int]
    geometry_index_by_code: dict[str, int]
    projection_repairs: tuple[str, ...] = ()

    def at_point(self, x_l93: float, y_l93: float) -> dict[str, Any] | None:
        """Return the containing commune, with deterministic overlap handling."""
        point = Point(x_l93, y_l93)
        matches: list[int] = []
        for candidate in self.tree.query(point):
            geometry_index = int(candidate)
            if self.geometries[geometry_index].covers(point):
                matches.append(geometry_index)
        if not matches:
            return None
        selected = min(
            matches,
            key=lambda index: (
                self.geometries[index].area,
                self.features[self.feature_indices[index]]["properties"]["code"],
            ),
        )
        return self.features[self.feature_indices[selected]]

    def feature_for_code(self, code: str) -> dict[str, Any] | None:
        """Return any commune feature, including records with null geometry."""
        feature_index = self.by_code.get(str(code))
        return self.features[feature_index] if feature_index is not None else None

    def geometry_for_code(self, code: str):
        """Return the metric geometry for a code, or None when unavailable."""
        geometry_index = self.geometry_index_by_code.get(str(code))
        return self.geometries[geometry_index] if geometry_index is not None else None


def build_commune_index(path: Path = COMMUNES) -> CommuneIndex:
    """Load processed features once and build their EPSG:2154 spatial index."""
    with path.open(encoding="utf-8") as source:
        collection = json.load(source)
    features = collection.get("features")
    if not isinstance(features, list) or not features:
        raise ValueError(f"Aucune commune dans {path}")

    codes: list[str] = []
    by_code: dict[str, int] = {}
    geometry_index_by_code: dict[str, int] = {}
    geometries: list[Any] = []
    feature_indices: list[int] = []
    projection_repairs: list[str] = []
    for feature_index, feature in enumerate(features):
        properties = feature.get("properties") or {}
        code = _text(properties.get("code"))
        if not code:
            raise ValueError(f"Commune sans code dans {path}")
        if code in by_code:
            raise ValueError(f"Code communal dupliqué dans {path}: {code}")
        by_code[code] = feature_index
        codes.append(code)

        geometry_data = feature.get("geometry")
        if geometry_data is None:
            # Keep the feature available to attribute-based future filters.
            continue
        geometry = shape(geometry_data)
        if (
            geometry.is_empty
            or not geometry.is_valid
            or geometry.geom_type not in {"Polygon", "MultiPolygon"}
        ):
            raise ValueError(f"Géométrie processed invalide pour la commune {code}")
        geometry = transform_geometry(geometry, _TO_L93.transform, interleaved=False)
        if not geometry.is_valid or geometry.geom_type not in {"Polygon", "MultiPolygon"}:
            projection_repairs.append(code)
            geometry = _repair_projected(geometry, code)
        geometry_index_by_code[code] = len(geometries)
        geometries.append(geometry)
        feature_indices.append(feature_index)

    if not geometries:
        raise ValueError(f"Aucune géométrie polygonale exploitable dans {path}")
    return CommuneIndex(
        features=tuple(features),
        geometries=tuple(geometries),
        feature_indices=tuple(feature_indices),
        tree=STRtree(geometries),
        codes=tuple(codes),
        by_code=by_code,
        geometry_index_by_code=geometry_index_by_code,
        projection_repairs=tuple(projection_repairs),
    )


_INDEX: CommuneIndex | None = None
_INDEX_LOCK = Lock()


def commune_index() -> CommuneIndex:
    """Return the process-wide commune index, built once at startup."""
    global _INDEX
    if _INDEX is not None:
        return _INDEX
    with _INDEX_LOCK:
        if _INDEX is None:
            _INDEX = build_commune_index()
    return _INDEX
