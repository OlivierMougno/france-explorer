"""Calculate information for one point from the processed project datasets."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
from pyproj import Transformer

try:
    from .weather_index import climate_pixels, france_geometry
except ImportError:  # Running this file directly from the scripts directory.
    from weather_index import climate_pixels, france_geometry


_TO_L93 = Transformer.from_crs("EPSG:4326", "EPSG:2154", always_xy=True)
_ALTITUDE_PIXEL_SIZE_M = 250.0
_CLIMATE_FIELDS = {
    "precipitation_liquid": "precipitation_liquid_mm_per_year",
    "precipitation_solid": "precipitation_solid_mm_per_year",
    "solar": "solar_MJ_m2_per_year",
    "temperature": "temperature_max_2021_2025_C",
}


def _point_in_france(x_l93: float, y_l93: float) -> bool:
    """Test the point center against the cached metropolitan boundary."""
    from rasterio.features import geometry_mask
    from rasterio.transform import from_origin

    transform = from_origin(
        x_l93 - _ALTITUDE_PIXEL_SIZE_M / 2,
        y_l93 + _ALTITUDE_PIXEL_SIZE_M / 2,
        _ALTITUDE_PIXEL_SIZE_M,
        _ALTITUDE_PIXEL_SIZE_M,
    )
    return bool(
        geometry_mask(
            [france_geometry("EPSG:2154")],
            out_shape=(1, 1),
            transform=transform,
            invert=True,
            all_touched=False,
        )[0, 0]
    )


def _read_altitude(path: Path, x_l93: float, y_l93: float) -> float | None:
    """Read one source pixel without resampling or loading the national raster."""
    import rasterio
    from rasterio.windows import Window

    with rasterio.open(path) as source:
        row, column = source.index(x_l93, y_l93)
        if not (0 <= row < source.height and 0 <= column < source.width):
            return None
        value = source.read(
            1,
            window=Window(column, row, 1, 1),
            masked=False,
        )[0, 0]
        if not np.isfinite(value):
            return None
        if source.nodata is not None and value == source.nodata:
            return None
        return float(value)


def _nearest_feature(tree, features: list[dict[str, Any]], x_l93: float, y_l93: float):
    """Return the distance and source feature aligned with a KD-tree result."""
    if len(features) != tree.n:
        raise ValueError("Les métadonnées ne correspondent pas à l’index spatial")
    distances, indices = tree.query(
        np.array([[x_l93, y_l93]], dtype=np.float64),
        k=1,
        p=2,
        workers=1,
    )
    index = int(indices[0])
    if not 0 <= index < len(features):
        raise ValueError("Index de point source invalide")
    return float(distances[0]), features[index]


def _name(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_finite_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def calculate_point_info(
    longitude: float,
    latitude: float,
    *,
    altitude_path: Path,
    station_index,
    station_features: list[dict[str, Any]],
    waterfall_index,
    waterfall_features: list[dict[str, Any]],
    climate_index,
    commune_index=None,
    vote_index=None,
    population_evolution_index=None,
    apl_index=None,
    apl_under62: bool = False,
) -> dict[str, Any]:
    """Return altitude, climate, communal indicators, and nearest-point details."""
    longitude = float(longitude)
    latitude = float(latitude)
    if not (math.isfinite(longitude) and math.isfinite(latitude)):
        raise ValueError("coordonnées non finies")
    if not (-180 <= longitude <= 180 and -90 <= latitude <= 90):
        raise ValueError("coordonnées hors limites")

    x_l93, y_l93 = _TO_L93.transform(longitude, latitude)
    in_france = _point_in_france(x_l93, y_l93)
    altitude = _read_altitude(altitude_path, x_l93, y_l93)

    station_distance, station_feature = _nearest_feature(
        station_index, station_features, x_l93, y_l93,
    )
    waterfall_distance, waterfall_feature = _nearest_feature(
        waterfall_index, waterfall_features, x_l93, y_l93,
    )

    climate_values, climate_valid, climate_distances = climate_pixels(
        climate_index,
        np.array([x_l93], dtype=np.float64),
        np.array([y_l93], dtype=np.float64),
    )
    climate_available = bool(in_france and climate_valid[0])
    climate = {
        "available": climate_available,
        "distance_to_cell_m": float(climate_distances[0]),
    }
    for variable, output_name in _CLIMATE_FIELDS.items():
        climate[output_name] = (
            float(climate_values[variable][0]) if climate_available else None
        )

    commune_feature = (
        commune_index.at_point(x_l93, y_l93) if commune_index is not None else None
    )
    commune = None
    extreme_right_pct = None
    population_growth_pct = None
    apl_value = None
    apl_variable = None
    if commune_feature is not None:
        commune_properties = commune_feature.get("properties", {})
        commune = {
            "code": commune_properties.get("code"),
            "nom": commune_properties.get("nom"),
        }
        if vote_index is not None:
            extreme_right_pct = _optional_finite_float(
                vote_index.value_for_code(commune["code"])
            )
        if population_evolution_index is not None:
            population_growth_pct = _optional_finite_float(
                population_evolution_index.value_for_code(commune["code"])
            )
        if apl_index is not None:
            apl_variable = "62_or_less" if apl_under62 else "global"
            apl_value = _optional_finite_float(
                apl_index.value_for_code(commune["code"], under62=apl_under62)
            )

    station_properties = station_feature.get("properties", {})
    station_name = _name(station_properties.get("libelle"))
    if station_name is None:
        station_name = _name(station_properties.get("name"))
    waterfall_properties = waterfall_feature.get("properties", {})

    return {
        "longitude": longitude,
        "latitude": latitude,
        "in_france": in_france,
        "commune": commune,
        "extreme_right_pct": extreme_right_pct,
        "population_growth_pct": population_growth_pct,
        "apl_value": apl_value,
        "apl_variable": apl_variable,
        "altitude_m": altitude,
        "climate": climate,
        "nearest_station": {
            "name": station_name,
            "distance_m": station_distance,
        },
        "nearest_waterfall": {
            "name": _name(waterfall_properties.get("name")),
            "height_m": _optional_finite_float(waterfall_properties.get("height_m")),
            "distance_m": waterfall_distance,
        },
    }
