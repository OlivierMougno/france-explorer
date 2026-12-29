"""Build and validate the national 250 m BD ALTI mean mosaic.

Run with the project environment:
    .venv/Scripts/python.exe scripts/mosaic_altitude.py

The 75 m mosaic is temporary. Source GeoTIFFs are opened read-only and are
never modified. Resampling to 250 m uses GDAL's average resampler, which
ignores source NoData values.
"""

from __future__ import annotations

import argparse
import json
import math
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import Resampling
from rasterio.merge import merge
from rasterio.windows import Window
from rasterio.transform import from_origin
from rasterio.warp import reproject


PROJECT_ROOT = Path(__file__).resolve().parents[1]
INPUT_DIR = PROJECT_ROOT / "data" / "altitude" / "raw" / "bd_alti_75m" / "average"
OUTPUT_PATH = PROJECT_ROOT / "data" / "altitude" / "processed" / "france_altitude_250m.tif"
TARGET_RESOLUTION = 250.0
NODATA = -99999.0
EXPECTED_TILE_COUNT = 42


def open_sources(paths: list[Path]):
    """Open all tiles read-only and validate CRS, resolution and NoData."""
    sources = [rasterio.open(path, "r") for path in paths]
    reference = sources[0]
    for path, source in zip(paths, sources):
        if source.crs != reference.crs:
            raise ValueError(f"CRS incohérent : {path.name} ({source.crs})")
        if not math.isclose(abs(source.transform.a), 75.0) or not math.isclose(abs(source.transform.e), 75.0):
            raise ValueError(f"Résolution source inattendue : {path.name}")
        if source.dtypes != ("float32",):
            raise ValueError(f"Type source inattendu : {path.name} ({source.dtypes})")
        if source.nodata != NODATA:
            raise ValueError(f"NoData source inattendu : {path.name} ({source.nodata})")
    if reference.crs.to_epsg() != 2154:
        raise ValueError(f"Le CRS source doit être EPSG:2154, reçu {reference.crs}")
    return sources


def write_preview(dataset: rasterio.DatasetReader, destination: Path) -> dict:
    """Write a compact color-relief PNG using a downsampled raster read."""
    max_dimension = 1400
    scale = min(1.0, max_dimension / max(dataset.width, dataset.height))
    width = max(1, round(dataset.width * scale))
    height = max(1, round(dataset.height * scale))
    elevation = dataset.read(
        1,
        out_shape=(height, width),
        masked=True,
        resampling=Resampling.average,
    )
    valid = ~np.ma.getmaskarray(elevation)
    values = np.asarray(elevation.filled(0), dtype=np.float32)

    # A muted hypsometric ramp: lowlands green, mid elevations ochre, high
    # terrain slate. NoData stays transparent so the tile footprint is clear.
    stops = np.array([0, 500, 1500, 3000, 5000], dtype=np.float32)
    colors = np.array([
        [72, 132, 91],
        [178, 181, 111],
        [190, 145, 105],
        [133, 129, 126],
        [244, 245, 240],
    ], dtype=np.float32)
    clipped = np.clip(values, stops[0], stops[-1])
    rgb = np.stack([
        np.interp(clipped, stops, colors[:, channel]) for channel in range(3)
    ], axis=-1).astype(np.uint8)
    rgba = np.dstack((rgb, valid.astype(np.uint8) * 255))
    Image.fromarray(rgba, mode="RGBA").save(destination, optimize=True)
    return {"width_px": width, "height_px": height}


def inspect_source_seams(sources) -> dict:
    """Measure value jumps across shared source-tile edges, ignoring NoData."""
    all_deltas: list[np.ndarray] = []
    suspicious = 0
    joined_edges = 0
    edge_details = []
    for index, first in enumerate(sources):
        for second in sources[index + 1 :]:
            tolerance = 1e-6
            edge_pair = None
            same_vertical_span = (
                math.isclose(first.bounds.bottom, second.bounds.bottom, abs_tol=tolerance)
                and math.isclose(first.bounds.top, second.bounds.top, abs_tol=tolerance)
            )
            same_horizontal_span = (
                math.isclose(first.bounds.left, second.bounds.left, abs_tol=tolerance)
                and math.isclose(first.bounds.right, second.bounds.right, abs_tol=tolerance)
            )
            if same_vertical_span and math.isclose(first.bounds.right, second.bounds.left, abs_tol=tolerance):
                edge_pair = (
                    first.read(1, window=Window(first.width - 1, 0, 1, first.height))[:, 0],
                    second.read(1, window=Window(0, 0, 1, second.height))[:, 0],
                    first.read(1, window=Window(first.width - 2, 0, 1, first.height))[:, 0],
                    second.read(1, window=Window(1, 0, 1, second.height))[:, 0],
                )
            elif same_vertical_span and math.isclose(second.bounds.right, first.bounds.left, abs_tol=tolerance):
                edge_pair = (
                    second.read(1, window=Window(second.width - 1, 0, 1, second.height))[:, 0],
                    first.read(1, window=Window(0, 0, 1, first.height))[:, 0],
                    second.read(1, window=Window(second.width - 2, 0, 1, second.height))[:, 0],
                    first.read(1, window=Window(1, 0, 1, first.height))[:, 0],
                )
            elif same_horizontal_span and math.isclose(first.bounds.top, second.bounds.bottom, abs_tol=tolerance):
                edge_pair = (
                    first.read(1, window=Window(0, 0, first.width, 1))[0, :],
                    second.read(1, window=Window(0, second.height - 1, second.width, 1))[0, :],
                    first.read(1, window=Window(0, 1, first.width, 1))[0, :],
                    second.read(1, window=Window(0, second.height - 2, second.width, 1))[0, :],
                )
            elif same_horizontal_span and math.isclose(second.bounds.top, first.bounds.bottom, abs_tol=tolerance):
                edge_pair = (
                    second.read(1, window=Window(0, 0, second.width, 1))[0, :],
                    first.read(1, window=Window(0, first.height - 1, first.width, 1))[0, :],
                    second.read(1, window=Window(0, 1, second.width, 1))[0, :],
                    first.read(1, window=Window(0, first.height - 2, first.width, 1))[0, :],
                )
            if edge_pair is None:
                continue

            joined_edges += 1
            edge_a, edge_b, inner_a, inner_b = [np.asarray(values, dtype=np.float32) for values in edge_pair]
            valid = (edge_a != NODATA) & (edge_b != NODATA)
            if not np.any(valid):
                continue
            deltas = np.abs(edge_a[valid] - edge_b[valid])
            local = np.maximum(np.abs(edge_a[valid] - inner_a[valid]),
                               np.abs(edge_b[valid] - inner_b[valid]))
            pair_suspicious = int(np.count_nonzero(deltas > np.maximum(25.0, local * 5.0)))
            suspicious += pair_suspicious
            all_deltas.append(deltas)
            edge_details.append({
                "tiles": [first.name, second.name],
                "valid_samples": int(deltas.size),
                "mean_absolute_difference_m": float(deltas.mean()),
                "p95_absolute_difference_m": float(np.percentile(deltas, 95)),
                "maximum_absolute_difference_m": float(deltas.max()),
                "suspicious_samples_over_25m_or_5x_local_gradient": pair_suspicious,
            })

    if not all_deltas:
        return {"joined_edge_pairs": joined_edges, "edge_pairs": edge_details, "valid_edge_samples": 0,
                "suspicious_samples_over_25m_or_5x_local_gradient": 0}
    deltas = np.concatenate(all_deltas)
    return {
        "joined_edge_pairs": joined_edges,
        "edge_pairs": edge_details,
        "valid_edge_samples": int(deltas.size),
        "mean_absolute_edge_difference_m": float(deltas.mean()),
        "p95_absolute_edge_difference_m": float(np.percentile(deltas, 95)),
        "maximum_absolute_edge_difference_m": float(deltas.max()),
        "suspicious_samples_over_25m_or_5x_local_gradient": suspicious,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=INPUT_DIR)
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    args = parser.parse_args()
    input_dir = args.input.resolve()
    output_path = args.output.resolve()
    paths = sorted(path for path in input_dir.rglob("*") if path.is_file() and path.suffix.lower() == ".tif")
    if len(paths) != EXPECTED_TILE_COUNT:
        parser.error(f"42 dalles attendues dans average/, trouvées : {len(paths)}")
    if any(path.resolve() == output_path for path in paths):
        parser.error("La sortie ne peut pas remplacer une dalle source.")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    sources = open_sources(paths)
    try:
        seam_metrics = inspect_source_seams(sources)
        left = min(source.bounds.left for source in sources)
        bottom = min(source.bounds.bottom for source in sources)
        right = max(source.bounds.right for source in sources)
        top = max(source.bounds.top for source in sources)
        width = round((right - left) / TARGET_RESOLUTION)
        height = round((top - bottom) / TARGET_RESOLUTION)
        transform = from_origin(left, top, TARGET_RESOLUTION, TARGET_RESOLUTION)

        intermediate_profile = {
            "driver": "GTiff",
            "width": round((right - left) / 75.0),
            "height": round((top - bottom) / 75.0),
            "count": 1,
            "dtype": "float32",
            "crs": sources[0].crs,
            "transform": from_origin(left, top, 75.0, 75.0),
            "nodata": NODATA,
            "tiled": True,
            "blockxsize": 512,
            "blockysize": 512,
            "compress": "deflate",
            "predictor": 3,
            "bigtiff": "IF_SAFER",
        }
        final_profile = intermediate_profile | {
            "width": width,
            "height": height,
            "transform": transform,
            "blockxsize": 512,
            "blockysize": 512,
        }

        with tempfile.TemporaryDirectory(prefix="bd_alti_mosaic_", dir=output_path.parent) as temp_dir:
            intermediate_path = Path(temp_dir) / "mosaic_75m.tif"
            print(f"Mosaïque intermédiaire 75 m : {intermediate_profile['width']} x {intermediate_profile['height']} px")
            merge(
                sources,
                bounds=(left, bottom, right, top),
                res=(75.0, 75.0),
                nodata=NODATA,
                dtype="float32",
                method="first",
                target_aligned_pixels=True,
                mem_limit=128,
                dst_path=intermediate_path,
                dst_kwds=intermediate_profile,
            )

            print(f"Rééchantillonnage moyen à {TARGET_RESOLUTION:g} m…")
            with rasterio.open(intermediate_path, "r") as mosaic:
                with rasterio.open(output_path, "w", **final_profile) as destination:
                    reproject(
                        source=rasterio.band(mosaic, 1),
                        destination=rasterio.band(destination, 1),
                        src_transform=mosaic.transform,
                        src_crs=mosaic.crs,
                        src_nodata=NODATA,
                        dst_transform=transform,
                        dst_crs=mosaic.crs,
                        dst_nodata=NODATA,
                        resampling=Resampling.average,
                        init_dest_nodata=True,
                        num_threads=2,
                    )

        # Validate output in blocks to keep memory use predictable.
        with rasterio.open(output_path, "r") as result:
            valid_count = 0
            nodata_count = 0
            minimum = math.inf
            maximum = -math.inf
            value_sum = 0.0
            for _, window in result.block_windows(1):
                values = result.read(1, window=window, masked=True)
                valid_values = values.compressed().astype(np.float64, copy=False)
                nodata_count += values.size - valid_values.size
                if valid_values.size:
                    valid_count += valid_values.size
                    minimum = min(minimum, float(valid_values.min()))
                    maximum = max(maximum, float(valid_values.max()))
                    value_sum += float(valid_values.sum(dtype=np.float64))

            total_count = valid_count + nodata_count
            nodata_percent = 100.0 * nodata_count / total_count
            stats = {
                "minimum_m": minimum if valid_count else None,
                "maximum_m": maximum if valid_count else None,
                "mean_m": value_sum / valid_count if valid_count else None,
                "valid_pixel_count": valid_count,
                "nodata_pixel_count": nodata_count,
                "nodata_percent": nodata_percent,
            }
            preview_path = output_path.with_name("france_altitude_250m_preview.png")
            preview_size = write_preview(result, preview_path)
            metadata = {
                "product": "BD ALTI 75 m - France métropolitaine, mosaïque moyenne",
                "output_file": output_path.name,
                "output_size_bytes": output_path.stat().st_size,
                "source_directory": str(input_dir),
                "source_tile_count": len(paths),
                "source_tiles": [path.name for path in paths],
                "crs": result.crs.to_string(),
                "epsg": result.crs.to_epsg(),
                "width_px": result.width,
                "height_px": result.height,
                "resolution_x_m": abs(result.transform.a),
                "resolution_y_m": abs(result.transform.e),
                "dtype": result.dtypes[0],
                "nodata": result.nodata,
                "bounds": {
                    "left": result.bounds.left,
                    "bottom": result.bounds.bottom,
                    "right": result.bounds.right,
                    "top": result.bounds.top,
                },
                "resampling": "average (valid values only; NoData ignored)",
                "compression": result.compression.value if result.compression else None,
                "tiled": result.is_tiled,
                "statistics": stats,
                "seam_validation": {
                    "source_tiles_mosaicked_before_resampling": len(paths),
                    "method": "single 75 m mosaic resampled once, avoiding per-tile resampling seams",
                    "source_edge_check": seam_metrics,
                },
                "preview": {"file": preview_path.name} | preview_size,
                "created_utc": datetime.now(timezone.utc).isoformat(),
            }
            metadata_path = output_path.with_name("metadata.json")
            metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            if result.crs.to_epsg() != 2154:
                raise RuntimeError(f"Validation CRS échouée : {result.crs}")
            if not math.isclose(abs(result.transform.a), 250.0) or not math.isclose(abs(result.transform.e), 250.0):
                raise RuntimeError(f"Validation résolution échouée : {result.res}")

        print(f"Dalles intégrées : {len(paths)} / {EXPECTED_TILE_COUNT}")
        print(f"Emprise EPSG:2154 : [{left:g}, {bottom:g}, {right:g}, {top:g}]")
        print(f"Sortie : {output_path} ({width} x {height} px, 250 m, float32)")
        print(f"Statistiques valides (m) : min {stats['minimum_m']:.2f}, max {stats['maximum_m']:.2f}, moyenne {stats['mean_m']:.2f}")
        print(f"NoData : {stats['nodata_percent']:.2f}% ({nodata_count:,} px)")
        print(f"Aperçu : {preview_path}")
        print(f"Métadonnées : {metadata_path}")
    finally:
        for source in sources:
            source.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
