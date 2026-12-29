"""Create a browser-friendly COG copy of the numeric altitude raster."""

from __future__ import annotations

from pathlib import Path

import rasterio
from rasterio.shutil import copy as copy_raster


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE = PROJECT_ROOT / "data" / "altitude" / "processed" / "france_altitude_250m.tif"
DESTINATION = PROJECT_ROOT / "data" / "altitude" / "derived" / "france_altitude_250m_cog.tif"


def main() -> None:
    if not SOURCE.is_file():
        raise FileNotFoundError(f"Raster altitude source absent : {SOURCE}")
    DESTINATION.parent.mkdir(parents=True, exist_ok=True)
    copy_raster(
        SOURCE,
        DESTINATION,
        driver="COG",
        compress="DEFLATE",
        blocksize=512,
        # Nearest preserves real source elevations used by numeric interval filters.
        overview_resampling="NEAREST",
        BIGTIFF="IF_SAFER",
        NUM_THREADS="ALL_CPUS",
    )

    with rasterio.open(DESTINATION) as raster:
        if raster.crs.to_epsg() != 2154:
            raise RuntimeError(f"Le COG doit rester en EPSG:2154, reçu {raster.crs}")
        if raster.dtypes != ("float32",) or raster.nodata != -99999:
            raise RuntimeError("Le COG n’a pas conservé le type float32 ou la valeur NoData source.")
        print(f"COG créé : {DESTINATION}")
        print(f"Dimensions : {raster.width} x {raster.height} px")
        print(f"CRS / résolution : {raster.crs} / {raster.res}")
        print(f"Overviews : {raster.overviews(1)}")
        print(f"Taille : {DESTINATION.stat().st_size:,} octets")


if __name__ == "__main__":
    main()
