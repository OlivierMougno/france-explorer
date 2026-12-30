"""Serve France Explorer files and on-demand numeric raster tiles locally."""

from __future__ import annotations

import argparse
import json
import math
from io import BytesIO
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Lock
from urllib.parse import parse_qs, unquote, urlsplit

try:
    from .weather_index import VARIABLES as CLIMATE_VARIABLES
    from .weather_index import climate_index, climate_pixels, climate_pixels_from_points, france_tile_mask
except ImportError:  # Running this file directly from the scripts directory.
    from weather_index import VARIABLES as CLIMATE_VARIABLES
    from weather_index import climate_index, climate_pixels, climate_pixels_from_points, france_tile_mask

try:
    from .point_info import calculate_point_info
    from .commune_index import commune_index
except ImportError:  # Running this file directly from the scripts directory.
    from point_info import calculate_point_info
    from commune_index import commune_index

try:
    from .vote_index import vote_index
    from .vote_tiles import vote_tile_mask
except ImportError:  # Running this file directly from the scripts directory.
    from vote_index import vote_index
    from vote_tiles import vote_tile_mask

try:
    from .population_evolution_index import (
        DEFAULT_POPULATION_GROWTH,
        POPULATION_GROWTH_MAX,
        POPULATION_GROWTH_MIN,
        population_evolution_index,
    )
    from .population_evolution_tiles import population_evolution_tile_mask
except ImportError:  # Running this file directly from the scripts directory.
    from population_evolution_index import (
        DEFAULT_POPULATION_GROWTH,
        POPULATION_GROWTH_MAX,
        POPULATION_GROWTH_MIN,
        population_evolution_index,
    )
    from population_evolution_tiles import population_evolution_tile_mask

try:
    from .apl_index import (
        APL_MAX,
        APL_MIN,
        DEFAULT_APL_MAX,
        DEFAULT_APL_MIN,
        apl_index,
    )
    from .apl_tiles import apl_tile_mask
except ImportError:  # Running this file directly from the scripts directory.
    from apl_index import (
        APL_MAX,
        APL_MIN,
        DEFAULT_APL_MAX,
        DEFAULT_APL_MIN,
        apl_index,
    )
    from apl_tiles import apl_tile_mask


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ALTITUDE_COG = PROJECT_ROOT / "data" / "altitude" / "derived" / "france_altitude_250m_cog.tif"
RAILWAY_STATIONS = PROJECT_ROOT / "data" / "railways" / "processed" / "stations_voyageurs.geojson"
WATERFALLS = PROJECT_ROOT / "data" / "waterfalls" / "processed" / "cascades.geojson"
WEB_MERCATOR_LIMIT = 20_037_508.342789244
_STATION_TREE = None
_STATION_FEATURES = None
_WATERFALL_TREE = None
_WATERFALL_DESCRIBED_TREE = None
_WATERFALL_FEATURES = None
_WATERFALL_DESCRIBED_FEATURES = None
_STATION_TREE_LOCK = Lock()
_WATERFALL_TREE_LOCK = Lock()
DEFAULT_MAX_WORKERS = 2


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """HTTP server with a bounded number of active requests."""

    def __init__(self, server_address, handler_class, max_workers: int = DEFAULT_MAX_WORKERS):
        if max_workers < 1:
            raise ValueError("max_workers doit être au moins égal à 1")
        self._request_slots = BoundedSemaphore(max_workers)
        super().__init__(server_address, handler_class)


class BoundedRequestHandler(BaseHTTPRequestHandler):
    """Limit request work without holding a slot while a connection is idle."""

    def parse_request(self):
        if not super().parse_request():
            return False
        slots = getattr(self.server, "_request_slots", None)
        if slots is not None:
            slots.acquire()
            self._request_slot_acquired = True
        return True

    def handle_one_request(self):
        self._request_slot_acquired = False
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            self.close_connection = True
        finally:
            if self._request_slot_acquired:
                self.server._request_slots.release()
                self._request_slot_acquired = False


def render_altitude_tile(zoom: int, x: int, y: int, minimum: float, maximum: float) -> bytes:
    """Compatibility wrapper for an altitude-only tile request."""
    return render_criteria_tile(
        zoom, x, y,
        altitude_active=True,
        minimum=minimum,
        maximum=maximum,
        railway_active=False,
        radius_m=30_000,
        waterfall_active=False,
        waterfall_radius_m=50_000,
    )


def station_tree():
    """Load the cleaned metric station points and build their KD-tree once."""
    import numpy as np

    global _STATION_TREE, _STATION_FEATURES
    if _STATION_TREE is not None:
        return _STATION_TREE
    with _STATION_TREE_LOCK:
        if _STATION_TREE is not None:
            return _STATION_TREE
        from scipy.spatial import cKDTree

        with RAILWAY_STATIONS.open(encoding="utf-8") as file:
            collection = json.load(file)
        features = collection["features"]
        coordinates = [
            (float(feature["properties"]["x_l93"]), float(feature["properties"]["y_l93"]))
            for feature in features
        ]
        if not coordinates:
            raise ValueError(f"Aucune gare dans {RAILWAY_STATIONS}")
        tree = cKDTree(np.asarray(coordinates, dtype=np.float64), compact_nodes=True, balanced_tree=True)
        _STATION_FEATURES = features
        _STATION_TREE = tree
    return _STATION_TREE


def station_features() -> list[dict]:
    """Return station properties aligned with the cached tree indices."""
    station_tree()
    return _STATION_FEATURES


def waterfall_tree():
    """Build full and named-or-measured cascade indexes from processed GeoJSON once."""
    import numpy as np

    global _WATERFALL_TREE, _WATERFALL_DESCRIBED_TREE
    global _WATERFALL_FEATURES, _WATERFALL_DESCRIBED_FEATURES
    if _WATERFALL_TREE is not None:
        return _WATERFALL_TREE
    with _WATERFALL_TREE_LOCK:
        if _WATERFALL_TREE is not None:
            return _WATERFALL_TREE
        from scipy.spatial import cKDTree
        from rasterio.warp import transform

        with WATERFALLS.open(encoding="utf-8") as file:
            collection = json.load(file)
        features = collection["features"]
        if not features:
            raise ValueError(f"Aucune cascade dans {WATERFALLS}")
        longitudes = [float(f["geometry"]["coordinates"][0]) for f in features]
        latitudes = [float(f["geometry"]["coordinates"][1]) for f in features]
        x_l93, y_l93 = transform(
            "EPSG:4326", "EPSG:2154",
            longitudes,
            latitudes,
        )
        metric_coordinates = np.column_stack((x_l93, y_l93)).astype(np.float64, copy=False)
        full_tree = cKDTree(
            metric_coordinates, compact_nodes=True, balanced_tree=True,
        )
        described_indices = [
            index for index, feature in enumerate(features)
            if (feature["properties"].get("name") and str(feature["properties"].get("name")).strip())
            or feature["properties"].get("height_m") is not None
        ]
        if not described_indices:
            raise ValueError("Aucune cascade ne possède de nom ou de hauteur")
        described_features = [features[index] for index in described_indices]
        described_tree = cKDTree(
            metric_coordinates[described_indices], compact_nodes=True, balanced_tree=True,
        )
        _WATERFALL_FEATURES = features
        _WATERFALL_DESCRIBED_FEATURES = described_features
        _WATERFALL_TREE = full_tree
        _WATERFALL_DESCRIBED_TREE = described_tree
    return _WATERFALL_TREE


def waterfall_described_tree():
    """Return the cached index for cascades with name or height."""
    waterfall_tree()  # Builds both indexes and projects the source coordinates once.
    return _WATERFALL_DESCRIBED_TREE


def waterfall_features(described_only: bool = False) -> list[dict]:
    """Return cascade properties aligned with the selected cached tree."""
    waterfall_tree()
    return _WATERFALL_DESCRIBED_FEATURES if described_only else _WATERFALL_FEATURES


def initialize_spatial_indexes() -> None:
    """Build all point indexes before the HTTP server starts serving tiles."""
    station_tree()
    waterfall_tree()
    climate_index()
    commune_index()
    vote_index()
    population_evolution_index()
    apl_index()


def _distance_mask_from_points(tree, points, radius_m: float):
    distances, _ = tree.query(points, k=1, p=2, workers=1)
    return distances <= radius_m


def railway_distance_mask(tree, x_l93, y_l93, radius_m: float):
    """Return whether each metric coordinate is within the inclusive radius."""
    import numpy as np

    points = np.column_stack((x_l93, y_l93))
    return _distance_mask_from_points(tree, points, radius_m)


def waterfall_distance_mask(tree, x_l93, y_l93, radius_m: float):
    """Return whether metric coordinates are within the cascade radius."""
    return railway_distance_mask(tree, x_l93, y_l93, radius_m)


def _read_vrt_window(raster, window, destination, chunk_size: int = 64) -> None:
    """Read a VRT window in chunks without changing its resampling grid."""
    from rasterio.enums import Resampling
    from rasterio.windows import Window

    if chunk_size <= 0:
        raise ValueError("chunk_size doit être positif")
    rows, columns = destination.shape
    for row_start in range(0, rows, chunk_size):
        row_end = min(rows, row_start + chunk_size)
        for column_start in range(0, columns, chunk_size):
            column_end = min(columns, column_start + chunk_size)
            chunk_window = Window(
                window.col_off + window.width * column_start / columns,
                window.row_off + window.height * row_start / rows,
                window.width * (column_end - column_start) / columns,
                window.height * (row_end - row_start) / rows,
            )
            destination[row_start:row_end, column_start:column_end] = raster.read(
                1,
                window=chunk_window,
                out_shape=(row_end - row_start, column_end - column_start),
                resampling=Resampling.nearest,
                masked=False,
            )


def render_criteria_tile(
    zoom: int,
    x: int,
    y: int,
    *,
    altitude_active: bool,
    minimum: float,
    maximum: float,
    railway_active: bool,
    radius_m: float,
    waterfall_active: bool = False,
    waterfall_radius_m: float = 50_000,
    waterfall_described_only: bool = False,
    precipitation_liquid_active: bool = False,
    precipitation_liquid_min: float = 354.12,
    precipitation_liquid_max: float = 2114.52,
    precipitation_solid_active: bool = False,
    precipitation_solid_min: float = 0.0,
    precipitation_solid_max: float = 1873.02,
    solar_active: bool = False,
    solar_min: float = 3151.9734,
    solar_max: float = 6485.726,
    temperature_active: bool = False,
    temperature_min: float = 14.2,
    temperature_max: float = 42.7,
    vote_active: bool = False,
    vote_max: float = 10.0,
    population_growth_active: bool = False,
    population_growth_threshold: float = DEFAULT_POPULATION_GROWTH,
    apl_active: bool = False,
    apl_min: float = DEFAULT_APL_MIN,
    apl_max: float = DEFAULT_APL_MAX,
    apl_under62: bool = False,
) -> bytes:
    """Render one tile from the intersection of enabled geographic criteria."""
    import numpy as np
    import rasterio
    from PIL import Image
    from rasterio.enums import Resampling
    from rasterio.vrt import WarpedVRT
    from rasterio.warp import transform
    from rasterio.windows import from_bounds

    tile_count = 1 << zoom
    span = (WEB_MERCATOR_LIMIT * 2) / tile_count
    left = -WEB_MERCATOR_LIMIT + x * span
    right = left + span
    top = WEB_MERCATOR_LIMIT - y * span
    bottom = top - span

    climate_ranges = {
        "precipitation_liquid": (precipitation_liquid_active, precipitation_liquid_min, precipitation_liquid_max),
        "precipitation_solid": (precipitation_solid_active, precipitation_solid_min, precipitation_solid_max),
        "solar": (solar_active, solar_min, solar_max),
        "temperature": (temperature_active, temperature_min, temperature_max),
    }
    active_climate_variables = tuple(
        name for name, (active, _, _) in climate_ranges.items() if active
    )
    climate_active = bool(active_climate_variables)
    needs_existing_criteria = altitude_active or railway_active or waterfall_active
    values = None
    if needs_existing_criteria:
        with rasterio.open(ALTITUDE_COG) as source:
            no_data = source.nodata
            with WarpedVRT(
                source,
                crs="EPSG:3857",
                resampling=Resampling.nearest,
                nodata=source.nodata,
            ) as raster:
                overlap_left = max(left, raster.bounds.left)
                overlap_right = min(right, raster.bounds.right)
                overlap_bottom = max(bottom, raster.bounds.bottom)
                overlap_top = min(top, raster.bounds.top)
                values = np.full((256, 256), source.nodata, dtype=np.float32)
                if overlap_left < overlap_right and overlap_bottom < overlap_top:
                    pixel_size = span / 256
                    column_start = max(0, int((overlap_left - left) / pixel_size))
                    column_end = min(256, int(np.ceil((overlap_right - left) / pixel_size)))
                    row_start = max(0, int((top - overlap_top) / pixel_size))
                    row_end = min(256, int(np.ceil((top - overlap_bottom) / pixel_size)))
                    window = from_bounds(
                        overlap_left, overlap_bottom, overlap_right, overlap_top,
                        transform=raster.transform,
                    )
                    _read_vrt_window(
                        raster,
                        window,
                        values[row_start:row_end, column_start:column_end],
                    )
        admissible = np.isfinite(values) & (values != no_data)
    else:
        admissible = np.ones((256, 256), dtype=bool)
    if (
        not needs_existing_criteria
        and not climate_active
        and not vote_active
        and not population_growth_active
        and not apl_active
    ):
        admissible.fill(False)
    if altitude_active:
        admissible &= (values >= minimum) & (values <= maximum)
    if railway_active or waterfall_active or climate_active:
        pixel_columns = left + (np.arange(256, dtype=np.float64) + 0.5) * (span / 256)
        pixel_rows = top - (np.arange(256, dtype=np.float64) + 0.5) * (span / 256)
        web_x, web_y = np.meshgrid(pixel_columns, pixel_rows)
        x_l93, y_l93 = transform(
            "EPSG:3857",
            "EPSG:2154",
            web_x.ravel(),
            web_y.ravel(),
        )
        x_l93 = np.asarray(x_l93)
        y_l93 = np.asarray(y_l93)
        points = np.column_stack((x_l93, y_l93))

    if railway_active:
        near_station = _distance_mask_from_points(
            station_tree(), points, radius_m,
        ).reshape((256, 256))
        admissible &= near_station

    if waterfall_active:
        near_waterfall = _distance_mask_from_points(
            waterfall_described_tree() if waterfall_described_only else waterfall_tree(),
            points,
            waterfall_radius_m,
        ).reshape((256, 256))
        admissible &= near_waterfall
    if climate_active:
        admissible &= france_tile_mask(left, bottom, right, top)
    if vote_active:
        admissible &= vote_tile_mask(left, bottom, right, top, vote_max)
    if population_growth_active:
        admissible &= population_evolution_tile_mask(
            left, bottom, right, top, population_growth_threshold,
        )
    if apl_active:
        admissible &= apl_tile_mask(
            left, bottom, right, top, apl_min, apl_max, apl_under62,
        )

    rgba = np.zeros((256, 256, 4), dtype=np.uint8)
    if climate_active:
        climate_values, climate_valid, _ = climate_pixels_from_points(
            climate_index(), points, variables=active_climate_variables,
        )
        climate_valid = climate_valid.reshape((256, 256))
        visible = admissible & climate_valid
        for variable, (active, lower, upper) in climate_ranges.items():
            if active:
                variable_values = climate_values[variable].reshape((256, 256))
                visible &= (variable_values >= lower) & (variable_values <= upper)
        rgba[visible] = (229, 57, 53, 128)
    else:
        rgba[admissible] = (229, 57, 53, 128)
    output = BytesIO()
    Image.fromarray(rgba).save(output, format="PNG", optimize=True)
    return output.getvalue()


class RangeFileHandler(BoundedRequestHandler):
    """Minimal static handler supporting one RFC 7233 byte range per request."""

    protocol_version = "HTTP/1.1"

    def do_HEAD(self) -> None:
        self._send_file(include_body=False)

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path == "/api/point":
            self._send_point(parse_qs(parsed.query))
            return
        if parsed.path.startswith("/api/criteria/tiles/"):
            self._send_criteria_tile(parsed.path, parse_qs(parsed.query))
            return
        if parsed.path.startswith("/api/altitude/tiles/"):
            self._send_altitude_tile(parsed.path, parse_qs(parsed.query))
            return
        self._send_file(include_body=True)

    def _send_point(self, query: dict[str, list[str]]) -> None:
        try:
            described_value = query.get("waterfall_described", ["1"])[0]
            if described_value not in {"0", "1"}:
                raise ValueError("waterfall_described doit valoir 0 ou 1")
            described_only = described_value == "1"
            apl_under62_value = query.get("apl_under62", ["0"])[0]
            if apl_under62_value not in {"0", "1"}:
                raise ValueError("apl_under62 doit valoir 0 ou 1")
            apl_under62 = apl_under62_value == "1"
            body = calculate_point_info(
                float(query["lon"][0]),
                float(query["lat"][0]),
                altitude_path=ALTITUDE_COG,
                station_index=station_tree(),
                station_features=station_features(),
                waterfall_index=(
                    waterfall_described_tree() if described_only else waterfall_tree()
                ),
                waterfall_features=waterfall_features(described_only),
                climate_index=climate_index(),
                commune_index=commune_index(),
                vote_index=vote_index(),
                population_evolution_index=population_evolution_index(),
                apl_index=apl_index(),
                apl_under62=apl_under62,
            )
        except (KeyError, IndexError, TypeError, ValueError) as error:
            self._send_json({"error": f"paramètres de point invalides : {error}"}, status=400)
            return
        except Exception as error:
            self._send_json({"error": f"erreur de calcul du point : {error}"}, status=500)
            return
        self._send_json(body)

    def _send_criteria_tile(self, path: str, query: dict[str, list[str]]) -> None:
        try:
            zoom, x, y = (
                int(value)
                for value in path.removeprefix("/api/criteria/tiles/").removesuffix(".png").split("/")
            )
            altitude_active = query["altitude"][0] == "1"
            railway_active = query["railway"][0] == "1"
            waterfall_active = query.get("waterfall", ["0"])[0] == "1"
            waterfall_described_only = query.get("waterfall_described", ["0"])[0] == "1"
            minimum = float(query["min"][0])
            maximum = float(query["max"][0])
            radius_km = float(query["radius_km"][0])
            waterfall_radius_km = float(query.get("waterfall_radius_km", ["50"])[0])
            vote_active = query.get("vote_active", ["0"])[0] == "1"
            vote_max = float(query.get("vote_max", ["10"])[0])
            population_growth_active = query.get("population_growth_active", ["0"])[0] == "1"
            population_growth_threshold = float(query.get(
                "population_growth_threshold", [str(DEFAULT_POPULATION_GROWTH)]
            )[0])
            apl_active = query.get("apl_active", ["0"])[0] == "1"
            apl_under62_value = query.get("apl_under62", ["0"])[0]
            if apl_under62_value not in {"0", "1"}:
                raise ValueError("apl_under62 doit valoir 0 ou 1")
            apl_under62 = apl_under62_value == "1"
            apl_min = float(query.get("apl_min", [str(DEFAULT_APL_MIN)])[0].replace(",", "."))
            apl_max = float(query.get("apl_max", [str(DEFAULT_APL_MAX)])[0].replace(",", "."))
            if not (0 <= zoom <= 18 and 0 <= x < (1 << zoom) and 0 <= y < (1 << zoom)):
                raise ValueError("coordonnées de tuile hors limites")
            climate_ranges = {}
            for name in CLIMATE_VARIABLES:
                active = query.get(f"{name}_active", ["0"])[0] == "1"
                lower = float(query.get(f"{name}_min", [str(CLIMATE_VARIABLES[name]["minimum"])])[0])
                upper = float(query.get(f"{name}_max", [str(CLIMATE_VARIABLES[name]["maximum"])])[0])
                spec = CLIMATE_VARIABLES[name]
                if active and not (spec["minimum"] <= lower <= upper <= spec["maximum"]):
                    raise ValueError(f"plage climatique invalide pour {name}")
                climate_ranges[name] = (active, lower, upper)
            if not (
                altitude_active or railway_active or waterfall_active or vote_active
                or population_growth_active or apl_active
                or any(item[0] for item in climate_ranges.values())
            ):
                raise ValueError("au moins un critère doit être actif")
            if apl_active and (
                not math.isfinite(apl_min)
                or not math.isfinite(apl_max)
                or not APL_MIN <= apl_min <= apl_max <= APL_MAX
            ):
                raise ValueError("plage APL invalide")
            if vote_active and (not math.isfinite(vote_max) or not 0 <= vote_max <= 100):
                raise ValueError("maximum de vote invalide")
            if population_growth_active and (
                not math.isfinite(population_growth_threshold)
                or not POPULATION_GROWTH_MIN <= population_growth_threshold <= POPULATION_GROWTH_MAX
            ):
                raise ValueError("seuil de croissance invalide")
            if not (-100 <= minimum <= 5000 and -100 <= maximum <= 5000 and minimum <= maximum):
                raise ValueError("bornes d’altitude invalides")
            if not (radius_km.is_integer() and 1 <= radius_km <= 50):
                raise ValueError("le rayon doit être un nombre entier compris entre 1 et 50 km")
            if not (waterfall_radius_km.is_integer() and 1 <= waterfall_radius_km <= 50):
                raise ValueError("le rayon des cascades doit être un nombre entier compris entre 1 et 50 km")
            body = render_criteria_tile(
                zoom,
                x,
                y,
                altitude_active=altitude_active,
                minimum=minimum,
                maximum=maximum,
                railway_active=railway_active,
                radius_m=radius_km * 1000,
                waterfall_active=waterfall_active,
                waterfall_radius_m=waterfall_radius_km * 1000,
                waterfall_described_only=waterfall_described_only,
                precipitation_liquid_active=climate_ranges["precipitation_liquid"][0],
                precipitation_liquid_min=climate_ranges["precipitation_liquid"][1],
                precipitation_liquid_max=climate_ranges["precipitation_liquid"][2],
                precipitation_solid_active=climate_ranges["precipitation_solid"][0],
                precipitation_solid_min=climate_ranges["precipitation_solid"][1],
                precipitation_solid_max=climate_ranges["precipitation_solid"][2],
                solar_active=climate_ranges["solar"][0],
                solar_min=climate_ranges["solar"][1],
                solar_max=climate_ranges["solar"][2],
                temperature_active=climate_ranges["temperature"][0],
                temperature_min=climate_ranges["temperature"][1],
                temperature_max=climate_ranges["temperature"][2],
                vote_active=vote_active,
                vote_max=vote_max,
                population_growth_active=population_growth_active,
                population_growth_threshold=population_growth_threshold,
                apl_active=apl_active,
                apl_min=apl_min,
                apl_max=apl_max,
                apl_under62=apl_under62,
            )
        except (KeyError, IndexError, TypeError, ValueError) as error:
            self._send_error_json(400, f"paramètres de tuile invalides : {error}")
            return
        except Exception as error:
            self._send_error_json(500, f"erreur de rendu des critères géographiques : {error}")
            return
        self._send_png(body)

    def _send_altitude_tile(self, path: str, query: dict[str, list[str]]) -> None:
        try:
            zoom, x, y = (int(value) for value in path.removeprefix("/api/altitude/tiles/").removesuffix(".png").split("/"))
            minimum = float(query["min"][0])
            maximum = float(query["max"][0])
            if not (0 <= zoom <= 18 and 0 <= x < (1 << zoom) and 0 <= y < (1 << zoom)):
                raise ValueError("coordonnées de tuile hors limites")
            if not (-100 <= minimum <= 5000 and -100 <= maximum <= 5000 and minimum <= maximum):
                raise ValueError("bornes d’altitude invalides")
            body = render_altitude_tile(zoom, x, y, minimum, maximum)
        except (KeyError, IndexError, TypeError, ValueError) as error:
            self._send_error_json(400, f"Paramètres de tuile invalides : {error}")
            return
        except Exception as error:
            self._send_error_json(500, f"Erreur de rendu de la tuile d’altitude : {error}")
            return

        self._send_png(body)

    def _send_error_json(self, status: int, message: str) -> None:
        """Keep API error details in UTF-8 instead of a Latin-1 reason phrase."""
        self._send_json({"error": message}, status=status)

    def _write_chunk(self, chunk: bytes) -> bool:
        try:
            self.wfile.write(chunk)
            return True
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            return False

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self._write_chunk(body)

    def _send_png(self, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "private, max-age=3600")
        self.end_headers()
        self._write_chunk(body)

    def _send_file(self, include_body: bool) -> None:
        relative = unquote(urlsplit(self.path).path).lstrip("/") or "index.html"
        candidate = (PROJECT_ROOT / relative).resolve()
        if PROJECT_ROOT not in candidate.parents and candidate != PROJECT_ROOT:
            self.send_error(403)
            return
        if not candidate.is_file():
            self.send_error(404)
            return

        size = candidate.stat().st_size
        start, end = 0, size - 1
        status = 200
        range_header = self.headers.get("Range")
        if range_header:
            try:
                unit, requested = range_header.split("=", 1)
                first, last = requested.split(",", 1)[0].split("-", 1)
                if unit.strip().lower() != "bytes":
                    raise ValueError("unsupported range unit")
                if first:
                    start = int(first)
                    end = min(int(last), size - 1) if last else size - 1
                else:
                    suffix_length = int(last)
                    start = max(0, size - suffix_length)
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
            except (ValueError, TypeError):
                self.send_error(400, "Invalid Range header")
                return

        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", mimetypes.guess_type(candidate.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "public, max-age=3600")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()

        if include_body:
            with candidate.open("rb") as file:
                file.seek(start)
                remaining = length
                while remaining:
                    chunk = file.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    if not self._write_chunk(chunk):
                        return
                    remaining -= len(chunk)

    def log_message(self, format: str, *args: object) -> None:
        message = format % args
        # Successful tile requests are numerous during pan and zoom. Keep the
        # console useful by logging only HTTP errors and server-side failures.
        if message.startswith("code ") or any(f' {status} ' in message for status in range(400, 600)):
            print(f"{self.address_string()} - {message}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--max-workers", type=int, default=DEFAULT_MAX_WORKERS)
    args = parser.parse_args()
    if args.max_workers < 1:
        parser.error("--max-workers doit être au moins égal à 1")
    server = BoundedThreadingHTTPServer(
        (args.host, args.port), RangeFileHandler, max_workers=args.max_workers,
    )
    print(f"France Explorer : http://{args.host}:{args.port}/ (Ctrl+C pour arrêter)")
    try:
        initialize_spatial_indexes()
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServeur arrêté.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
