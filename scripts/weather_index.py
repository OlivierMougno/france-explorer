"""Cached nearest-neighbour access to the 2021–2025 climate metrics."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Lock

import numpy as np
import pyarrow.parquet as pq
from pyproj import Transformer
from scipy.spatial import cKDTree

try:
    from .single_flight import SingleFlight
except ImportError:  # Running this file directly from the scripts directory.
    from single_flight import SingleFlight


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CLIMATE_METRICS = PROJECT_ROOT / "data" / "weather" / "processed" / "climate_metrics_2021_2025.parquet"
FRANCE_BOUNDARY = PROJECT_ROOT / "data" / "weather" / "processed" / "france_metropole_boundary.geojson"
MAX_ASSIGNMENT_DISTANCE_M = 5_700.0
EXPECTED_POINT_COUNT = 9_892
FRANCE_MASK_CACHE_SIZE = 128

VARIABLES = {
    "precipitation_liquid": {
        "column": "precipitation_liquid_mean_annual_mm",
        "unit": "mm/an",
        "minimum": 354.12,
        "maximum": 2114.52,
    },
    "precipitation_solid": {
        "column": "precipitation_solid_mean_annual_mm",
        "unit": "mm/an",
        "minimum": 0.0,
        "maximum": 1873.02,
    },
    "solar": {
        "column": "solar_radiation_mean_annual_MJ_m2",
        "unit": "MJ/m²/an",
        "minimum": 3151.9734,
        "maximum": 6485.726,
    },
    "temperature": {
        "column": "temperature_max_2021_2025_C",
        "unit": "°C",
        "minimum": 15.8,
        "maximum": 42.7,
    },
}

_INDEX: ClimateIndex | None = None
_INDEX_LOCK = Lock()
_FRANCE_GEOMETRY_3857 = None
_FRANCE_GEOMETRY_2154 = None
_FRANCE_GEOMETRY_LOCK = Lock()
_FRANCE_MASK_FLIGHT = SingleFlight()


def france_geometry(target_crs: str):
    """Return the cached official-source metropolitan France boundary geometry."""
    global _FRANCE_GEOMETRY_3857, _FRANCE_GEOMETRY_2154
    if target_crs not in {"EPSG:3857", "EPSG:2154"}:
        raise ValueError(f"CRS de frontière non pris en charge: {target_crs}")
    cached = _FRANCE_GEOMETRY_3857 if target_crs == "EPSG:3857" else _FRANCE_GEOMETRY_2154
    if cached is not None:
        return cached
    with _FRANCE_GEOMETRY_LOCK:
        cached = _FRANCE_GEOMETRY_3857 if target_crs == "EPSG:3857" else _FRANCE_GEOMETRY_2154
        if cached is None:
            import json
            from rasterio.warp import transform_geom

            with FRANCE_BOUNDARY.open(encoding="utf-8") as source:
                feature = json.load(source)
            if feature.get("type") != "Feature" or not feature.get("geometry"):
                raise ValueError("Contour de la France métropolitaine absent ou invalide")
            geometry_3857 = transform_geom("EPSG:4326", "EPSG:3857", feature["geometry"])
            geometry_2154 = transform_geom("EPSG:4326", "EPSG:2154", feature["geometry"])
            _FRANCE_GEOMETRY_3857 = geometry_3857
            _FRANCE_GEOMETRY_2154 = geometry_2154
            cached = geometry_3857 if target_crs == "EPSG:3857" else geometry_2154
    return cached


def _france_tile_mask_uncached(left: float, bottom: float, right: float, top: float, size: int):
    from rasterio.features import geometry_mask
    from rasterio.transform import from_bounds

    mask = geometry_mask(
        [france_geometry("EPSG:3857")],
        out_shape=(size, size),
        transform=from_bounds(left, bottom, right, top, size, size),
        all_touched=False,
        invert=True,
    )
    mask.setflags(write=False)
    return mask


@lru_cache(maxsize=FRANCE_MASK_CACHE_SIZE)
def france_tile_mask(left: float, bottom: float, right: float, top: float, size: int = 256):
    """Rasterize the national boundary at tile pixel centers in Web Mercator."""
    return _FRANCE_MASK_FLIGHT.run(
        (left, bottom, right, top, size),
        lambda: _france_tile_mask_uncached(left, bottom, right, top, size),
    )


@dataclass(frozen=True)
class ClimateIndex:
    tree: cKDTree
    x_l93: np.ndarray
    y_l93: np.ndarray
    values: dict[str, np.ndarray]


def build_climate_index(path: Path = CLIMATE_METRICS) -> ClimateIndex:
    """Load, validate, and project the compact climate table exactly once."""
    table = pq.read_table(path)
    required = {"LAMBX_hm", "LAMBY_hm", *(spec["column"] for spec in VARIABLES.values())}
    missing = required.difference(table.column_names)
    if missing:
        raise ValueError(f"Colonnes météo manquantes dans {path.name}: {sorted(missing)}")
    if table.num_rows != EXPECTED_POINT_COUNT:
        raise ValueError(f"Nombre de mailles météo inattendu: {table.num_rows} (attendu {EXPECTED_POINT_COUNT})")

    lambx = table["LAMBX_hm"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
    lamby = table["LAMBY_hm"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
    if not (np.isfinite(lambx).all() and np.isfinite(lamby).all()):
        raise ValueError("Coordonnées LAMBX/LAMBY non finies")
    source_x_m = lambx * 100.0
    source_y_m = lamby * 100.0
    transformer = Transformer.from_crs("EPSG:27572", "EPSG:2154", always_xy=True)
    x_l93, y_l93 = transformer.transform(source_x_m, source_y_m)
    x_l93 = np.asarray(x_l93, dtype=np.float64)
    y_l93 = np.asarray(y_l93, dtype=np.float64)
    points = np.column_stack((x_l93, y_l93))
    if not np.isfinite(points).all():
        raise ValueError("Coordonnées climatiques invalides après reprojection EPSG:2154")
    if len(np.unique(points, axis=0)) != EXPECTED_POINT_COUNT:
        raise ValueError("Doublons de coordonnées détectés après reprojection")

    values = {
        variable: table[spec["column"]].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
        for variable, spec in VARIABLES.items()
    }
    if any(not np.isfinite(array).all() for array in values.values()):
        raise ValueError("Valeur climatique NoData ou non finie dans le Parquet")
    # SIM2 includes points outside metropolitan France. Rasterize the explicit
    # national contour on the source IGN grid and retain only points inside it.
    import rasterio
    from rasterio.features import rasterize
    from rasterio.transform import rowcol

    footprint = PROJECT_ROOT / "data" / "altitude" / "derived" / "france_altitude_250m_cog.tif"
    with rasterio.open(footprint) as source:
        territory = rasterize(
            [(france_geometry("EPSG:2154"), 1)],
            out_shape=(source.height, source.width),
            transform=source.transform,
            fill=0,
            dtype="uint8",
        )
        rows, columns = rowcol(source.transform, points[:, 0], points[:, 1])
        rows = np.asarray(rows)
        columns = np.asarray(columns)
        in_grid = (rows >= 0) & (rows < source.height) & (columns >= 0) & (columns < source.width)
        in_france = np.zeros(len(points), dtype=bool)
        in_france[in_grid] = territory[rows[in_grid], columns[in_grid]] == 1
    points = points[in_france]
    x_l93 = x_l93[in_france]
    y_l93 = y_l93[in_france]
    values = {name: array[in_france] for name, array in values.items()}
    if not len(points):
        raise ValueError("Aucun point climatique ne tombe dans l’emprise française IGN")
    tree = cKDTree(points, compact_nodes=True, balanced_tree=True)
    return ClimateIndex(tree=tree, x_l93=x_l93, y_l93=y_l93, values=values)


def climate_index() -> ClimateIndex:
    """Return the process-wide climate index, building it at server startup."""
    global _INDEX
    if _INDEX is not None:
        return _INDEX
    with _INDEX_LOCK:
        if _INDEX is None:
            _INDEX = build_climate_index()
    return _INDEX


def climate_pixels_from_points(
    index: ClimateIndex,
    points,
    variable: str | None = None,
    variables=None,
):
    """Return nearest values from precomputed points with one KD-tree lookup."""
    if variable is not None and variables is not None:
        raise ValueError("Utiliser variable ou variables, pas les deux")
    if variable is not None:
        if variable not in VARIABLES:
            raise ValueError(f"Variable climatique inconnue: {variable}")
        names = (variable,)
    elif variables is not None:
        names = tuple(variables)
        unknown = [name for name in names if name not in VARIABLES]
        if unknown:
            raise ValueError(f"Variables climatiques inconnues: {unknown}")
    else:
        names = tuple(index.values)

    distances, indices = index.tree.query(points, k=1, p=2, workers=1)
    valid = np.isfinite(distances) & (distances <= MAX_ASSIGNMENT_DISTANCE_M)
    nearest = (
        index.values[variable][indices]
        if variable is not None
        else {name: index.values[name][indices] for name in names}
    )
    return nearest, valid, distances


def climate_pixels(index: ClimateIndex, x_l93, y_l93, variable: str | None = None):
    """Return nearest values for one or all indicators with one vectorized lookup."""
    if variable is not None and variable not in VARIABLES:
        raise ValueError(f"Variable climatique inconnue: {variable}")
    points = np.column_stack((x_l93, y_l93))
    return climate_pixels_from_points(index, points, variable=variable)
