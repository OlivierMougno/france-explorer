"""Rasterize selected commune masks for individual map tiles."""

from __future__ import annotations

from functools import lru_cache
from threading import Lock

import numpy as np
from pyproj import Transformer
from rasterio.features import rasterize
from rasterio.transform import from_bounds
from rasterio.warp import transform_bounds
from shapely import make_valid, transform as transform_geometry
from shapely.geometry import box
from shapely.ops import unary_union

try:
    from .commune_index import commune_index
    from .vote_index import vote_index
    from .single_flight import SingleFlight
except ImportError:  # Running this file directly from the scripts directory.
    from commune_index import commune_index
    from vote_index import vote_index
    from single_flight import SingleFlight


_TO_3857 = Transformer.from_crs("EPSG:2154", "EPSG:3857", always_xy=True)
COMMUNE_RASTER_BATCH_SIZE = 512
COMMUNE_MASK_CACHE_SIZE = 128


def _polygon_parts(geometry):
    if geometry.geom_type == "Polygon":
        if not geometry.is_empty:
            yield geometry
        return
    if hasattr(geometry, "geoms"):
        for part in geometry.geoms:
            yield from _polygon_parts(part)


def _rasterizable(geometry, code: str):
    if geometry.is_empty:
        raise ValueError(f"Géométrie communale vide pour {code}")
    if not geometry.is_valid:
        geometry = make_valid(geometry)
    if geometry.geom_type not in {"Polygon", "MultiPolygon"}:
        parts = list(_polygon_parts(geometry))
        if not parts:
            raise ValueError(f"Aucune surface communale pour {code}")
        geometry = unary_union(parts)
    if not geometry.is_valid:
        geometry = make_valid(geometry)
        parts = list(_polygon_parts(geometry))
        if not parts:
            raise ValueError(f"Aucune surface communale après réparation pour {code}")
        geometry = unary_union(parts)
    if geometry.geom_type not in {"Polygon", "MultiPolygon"} or not geometry.is_valid:
        raise ValueError(f"Géométrie communale invalide pour {code}")
    return geometry


class CommuneTileMasker:
    """Build and cache binary commune masks for Web Mercator tiles.

    ``selected_codes`` receives a hashable selector. This lets communal
    criteria with different parameter shapes share the same rasterizer/cache.
    """

    def __init__(self, communes, selected_codes):
        self.communes = communes
        self._selected_codes = selected_codes
        self._single_flight = SingleFlight()

    def mask(self, left: float, bottom: float, right: float, top: float, selector, size: int = 256):
        try:
            hash(selector)
        except TypeError as error:
            raise ValueError("Le sélecteur communal doit être hachable") from error
        return self._mask_cached(left, bottom, right, top, selector, size)

    @lru_cache(maxsize=COMMUNE_MASK_CACHE_SIZE)
    def _mask_cached(self, left: float, bottom: float, right: float, top: float, selector, size: int):
        return self._single_flight.run(
            (left, bottom, right, top, selector, size),
            lambda: self._mask_uncached(left, bottom, right, top, selector, size),
        )

    def _mask_uncached(self, left: float, bottom: float, right: float, top: float, selector, size: int):
        if size <= 0:
            raise ValueError("La taille de tuile doit être positive")
        selected_codes = self._selected_codes(selector)
        if not selected_codes:
            return np.zeros((size, size), dtype=bool)

        bounds_l93 = transform_bounds(
            "EPSG:3857", "EPSG:2154", left, bottom, right, top, densify_pts=21,
        )
        tile_box = box(*bounds_l93)
        candidates = []
        for candidate in self.communes.tree.query(tile_box):
            geometry_index = int(candidate)
            feature_index = self.communes.feature_indices[geometry_index]
            code = self.communes.features[feature_index]["properties"]["code"]
            if code not in selected_codes:
                continue
            geometry = self.communes.geometries[geometry_index]
            if geometry.intersects(tile_box):
                candidates.append((geometry, code))

        if not candidates:
            return np.zeros((size, size), dtype=bool)
        mask = np.zeros((size, size), dtype=bool)
        tile_transform = from_bounds(left, bottom, right, top, size, size)
        for batch_start in range(0, len(candidates), COMMUNE_RASTER_BATCH_SIZE):
            shapes = []
            for geometry, code in candidates[batch_start:batch_start + COMMUNE_RASTER_BATCH_SIZE]:
                projected = transform_geometry(geometry, _TO_3857.transform, interleaved=False)
                shapes.append((_rasterizable(projected, code), 1))
            mask |= rasterize(
                shapes,
                out_shape=(size, size),
                transform=tile_transform,
                fill=0,
                dtype="uint8",
                all_touched=False,
            ).astype(bool)
        mask.setflags(write=False)
        return mask


class VoteTileMasker:
    """Compatibility wrapper for the strict extreme-right maximum filter."""

    def __init__(self, communes, votes):
        self._masker = CommuneTileMasker(communes, votes.selected_codes)

    def mask(self, left: float, bottom: float, right: float, top: float, maximum: float, size: int = 256):
        maximum = round(float(maximum), 6)
        return self._masker.mask(left, bottom, right, top, maximum, size)


_MASKER = None
_MASKER_LOCK = Lock()


def vote_tile_mask(left: float, bottom: float, right: float, top: float, maximum: float, size: int = 256):
    """Return a cached vote mask using the process-wide spatial indexes."""
    global _MASKER
    if _MASKER is None:
        with _MASKER_LOCK:
            if _MASKER is None:
                _MASKER = VoteTileMasker(commune_index(), vote_index())
    return _MASKER.mask(left, bottom, right, top, maximum, size)
