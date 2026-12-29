"""Inspect the IGN BD ALTI 75 m average GeoTIFF tiles without changing them.

Run from any directory with:
    python scripts/inspect_altitude.py

The CSV report is written under data/altitude/processed by default. This
script only opens input rasters in read-only mode; it never creates a mosaic
or resamples elevation data.
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass, field
from pathlib import Path

import rasterio


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = PROJECT_ROOT / "data" / "altitude" / "raw" / "bd_alti_75m" / "average"
DEFAULT_REPORT = PROJECT_ROOT / "data" / "altitude" / "processed" / "altitude_inspection.csv"


@dataclass
class Tile:
    """Metadata and spatial bounds for one raster tile."""

    path: Path
    width: int
    height: int
    resolution_x: float
    resolution_y: float
    epsg: str
    crs: str
    dtype: str
    nodata: float | int | None
    left: float
    bottom: float
    right: float
    top: float
    size_bytes: int
    overlaps: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)


def inspect_tile(path: Path) -> Tile:
    """Read raster metadata only; pixel arrays are never loaded."""
    with rasterio.open(path, "r") as raster:
        epsg_code = raster.crs.to_epsg() if raster.crs else None
        bounds = raster.bounds
        return Tile(
            path=path,
            width=raster.width,
            height=raster.height,
            resolution_x=abs(raster.transform.a),
            resolution_y=abs(raster.transform.e),
            epsg=f"EPSG:{epsg_code}" if epsg_code else "",
            crs=raster.crs.to_string() if raster.crs else "",
            dtype=", ".join(raster.dtypes),
            nodata=raster.nodata,
            left=bounds.left,
            bottom=bounds.bottom,
            right=bounds.right,
            top=bounds.top,
            size_bytes=path.stat().st_size,
        )


def inspect_layout(tiles: list[Tile]) -> tuple[int, int]:
    """Detect positive-area overlaps and edge gaps between tile pairs.

    Gap candidates are limited to pairs whose orthogonal bounds overlap and
    whose separation is no larger than one tile width/height. This avoids
    reporting every distant, geographically unrelated pair as a gap.
    """
    overlaps = 0
    gaps = 0

    def gap_is_covered(first: Tile, second: Tile, horizontal: bool, start: float,
                       end: float, orthogonal_start: float, orthogonal_end: float,
                       tolerance: float) -> bool:
        """Return true if another tile fills the interval between a pair."""
        for candidate in tiles:
            if candidate is first or candidate is second:
                continue
            if horizontal:
                covers_gap = candidate.left <= start + tolerance and candidate.right >= end - tolerance
                overlaps_strip = min(candidate.top, orthogonal_end) - max(candidate.bottom, orthogonal_start) > tolerance
            else:
                covers_gap = candidate.bottom <= start + tolerance and candidate.top >= end - tolerance
                overlaps_strip = min(candidate.right, orthogonal_end) - max(candidate.left, orthogonal_start) > tolerance
            if covers_gap and overlaps_strip:
                return True
        return False

    for index, first in enumerate(tiles):
        for second in tiles[index + 1 :]:
            overlap_x = min(first.right, second.right) - max(first.left, second.left)
            overlap_y = min(first.top, second.top) - max(first.bottom, second.bottom)
            tolerance = max(first.resolution_x, first.resolution_y,
                            second.resolution_x, second.resolution_y) * 1e-6

            if overlap_x > tolerance and overlap_y > tolerance:
                first.overlaps.append(second.path.name)
                second.overlaps.append(first.path.name)
                overlaps += 1
                continue

            horizontal_gap = max(first.left, second.left) - min(first.right, second.right)
            if overlap_y > tolerance and tolerance < horizontal_gap <= max(first.width * first.resolution_x, second.width * second.resolution_x) + tolerance:
                gap_start = min(first.right, second.right)
                gap_end = max(first.left, second.left)
                if not gap_is_covered(first, second, True, gap_start, gap_end,
                                      max(first.bottom, second.bottom), min(first.top, second.top), tolerance):
                    first.gaps.append(second.path.name)
                    second.gaps.append(first.path.name)
                    gaps += 1
                continue

            vertical_gap = max(first.bottom, second.bottom) - min(first.top, second.top)
            if overlap_x > tolerance and tolerance < vertical_gap <= max(first.height * first.resolution_y, second.height * second.resolution_y) + tolerance:
                gap_start = min(first.top, second.top)
                gap_end = max(first.bottom, second.bottom)
                if not gap_is_covered(first, second, False, gap_start, gap_end,
                                      max(first.left, second.left), min(first.right, second.right), tolerance):
                    first.gaps.append(second.path.name)
                    second.gaps.append(first.path.name)
                    gaps += 1

    return overlaps, gaps


def write_report(tiles: list[Tile], report_path: Path) -> None:
    """Write one metadata row per raster with layout flags."""
    report_path.parent.mkdir(parents=True, exist_ok=True)
    columns = [
        "filename", "width_px", "height_px", "resolution_x", "resolution_y",
        "epsg", "crs", "value_type", "nodata", "left", "bottom", "right",
        "top", "size_bytes", "overlap_with", "gap_with",
    ]
    with report_path.open("w", newline="", encoding="utf-8-sig") as output:
        writer = csv.DictWriter(output, fieldnames=columns)
        writer.writeheader()
        for tile in tiles:
            writer.writerow({
                "filename": str(tile.path.relative_to(PROJECT_ROOT)),
                "width_px": tile.width,
                "height_px": tile.height,
                "resolution_x": tile.resolution_x,
                "resolution_y": tile.resolution_y,
                "epsg": tile.epsg,
                "crs": tile.crs,
                "value_type": tile.dtype,
                "nodata": "" if tile.nodata is None else tile.nodata,
                "left": tile.left,
                "bottom": tile.bottom,
                "right": tile.right,
                "top": tile.top,
                "size_bytes": tile.size_bytes,
                "overlap_with": "; ".join(tile.overlaps),
                "gap_with": "; ".join(tile.gaps),
            })


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT,
                        help="Dossier average à inspecter (récursivement).")
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT,
                        help="Chemin du rapport CSV.")
    args = parser.parse_args()
    input_dir = args.input.resolve()

    if not input_dir.is_dir():
        parser.error(f"Dossier introuvable : {input_dir}")

    files = sorted(path for path in input_dir.rglob("*") if path.is_file() and path.suffix.lower() == ".tif")
    if not files:
        parser.error(f"Aucun fichier .tif trouvé dans : {input_dir}")

    tiles: list[Tile] = []
    errors: list[tuple[Path, str]] = []
    for path in files:
        try:
            tiles.append(inspect_tile(path))
        except Exception as error:  # Keep inspecting remaining files on a corrupt tile.
            errors.append((path, str(error)))

    overlap_pairs, gap_pairs = inspect_layout(tiles)
    write_report(tiles, args.output.resolve())
    total_bytes = sum(tile.size_bytes for tile in tiles)

    print(f"Dalles inspectées : {len(tiles)} / {len(files)}")
    for tile in tiles:
        print(f"\n{tile.path.name}")
        print(f"  Dimensions : {tile.width} x {tile.height} px")
        print(f"  Résolution : {tile.resolution_x:g} x {tile.resolution_y:g}")
        print(f"  CRS : {tile.epsg or 'EPSG inconnu'} ({tile.crs or 'non défini'})")
        print(f"  Type : {tile.dtype} | NoData : {tile.nodata}")
        print(f"  Emprise : [{tile.left:g}, {tile.bottom:g}, {tile.right:g}, {tile.top:g}]")
        print(f"  Taille : {tile.size_bytes:,} octets")
        print(f"  Chevauchements : {len(tile.overlaps)} | Espaces adjacents : {len(tile.gaps)}")

    print(f"\nVolume total : {total_bytes:,} octets ({total_bytes / 1_000_000_000:.3f} Go décimaux)")
    print(f"Paires en chevauchement : {overlap_pairs}")
    print(f"Paires avec espace : {gap_pairs}")
    print(f"Rapport CSV : {args.output.resolve()}")
    if errors:
        print(f"\nAnomalies de lecture : {len(errors)}")
        for path, message in errors:
            print(f"  {path.name}: {message}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
