import tempfile
import unittest
from pathlib import Path

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.windows import Window
from scipy.spatial import cKDTree

from scripts.serve_local import _read_vrt_window
from scripts.weather_index import ClimateIndex, climate_pixels_from_points


class VrtChunkTests(unittest.TestCase):
    def test_chunked_read_matches_direct_window_read(self):
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "source.tif"
            source = np.arange(40 * 30, dtype=np.float32).reshape(30, 40)
            source[0, 0] = -9999
            with rasterio.open(
                source_path,
                "w",
                driver="GTiff",
                height=30,
                width=40,
                count=1,
                dtype="float32",
                crs="EPSG:2154",
                transform=from_origin(600000, 6800000, 100, 100),
                nodata=-9999,
            ) as destination:
                destination.write(source, 1)

            with rasterio.open(source_path) as source_dataset:
                with WarpedVRT(
                    source_dataset,
                    crs="EPSG:3857",
                    resampling=Resampling.nearest,
                ) as vrt:
                    window = Window(
                        vrt.width * 0.17 + 0.23,
                        vrt.height * 0.21 + 0.31,
                        vrt.width * 0.55,
                        vrt.height * 0.45,
                    )
                    expected = vrt.read(
                        1,
                        window=window,
                        out_shape=(7, 11),
                        resampling=Resampling.nearest,
                        masked=False,
                    )
                    actual = np.full((7, 11), -123, dtype=np.float32)
                    _read_vrt_window(vrt, window, actual, chunk_size=3)
                    np.testing.assert_array_equal(actual, expected)

    def test_chunk_size_must_be_positive(self):
        with self.assertRaises(ValueError):
            _read_vrt_window(None, None, np.zeros((1, 1)), chunk_size=0)


class ClimateSelectionTests(unittest.TestCase):
    def test_selected_variables_are_returned_together(self):
        index = ClimateIndex(
            cKDTree(np.array([[0.0, 0.0]])),
            np.array([0.0]),
            np.array([0.0]),
            {
                "precipitation_liquid": np.array([10.0]),
                "precipitation_solid": np.array([20.0]),
                "solar": np.array([30.0]),
                "temperature": np.array([40.0]),
            },
        )
        values, valid, _ = climate_pixels_from_points(
            index,
            np.array([[1.0, 1.0]]),
            variables=("solar", "temperature"),
        )
        self.assertEqual(set(values), {"solar", "temperature"})
        self.assertEqual(values["solar"].tolist(), [30.0])
        self.assertEqual(values["temperature"].tolist(), [40.0])
        self.assertTrue(valid[0])

    def test_variable_and_variables_are_mutually_exclusive(self):
        index = ClimateIndex(
            cKDTree(np.array([[0.0, 0.0]])),
            np.array([0.0]),
            np.array([0.0]),
            {"solar": np.array([30.0])},
        )
        with self.assertRaises(ValueError):
            climate_pixels_from_points(
                index,
                np.array([[1.0, 1.0]]),
                variable="solar",
                variables=("solar",),
            )


if __name__ == "__main__":
    unittest.main()
