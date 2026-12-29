import unittest
from io import BytesIO
from unittest.mock import patch

import numpy as np
from PIL import Image
from pyproj import Transformer
from scipy.spatial import cKDTree

from scripts.serve_local import render_criteria_tile
from scripts.weather_index import (
    ClimateIndex,
    MAX_ASSIGNMENT_DISTANCE_M,
    VARIABLES,
    climate_index,
    climate_pixels,
)


class ClimateIndexTests(unittest.TestCase):
    def test_index_is_cached_and_values_align_to_all_points(self):
        first = climate_index()
        second = climate_index()
        self.assertIs(first, second)
        self.assertEqual(first.tree.n, 8593)
        for values in first.values.values():
            self.assertEqual(len(values), first.tree.n)

    def test_variables_not_modified_after_index_build(self):
        """VARIABLES must keep Parquet min/max values, not be overwritten by territorial mask."""
        original = {name: (spec["minimum"], spec["maximum"]) for name, spec in VARIABLES.items()}
        climate_index()
        for name, spec in VARIABLES.items():
            self.assertEqual(
                (spec["minimum"], spec["maximum"]), original[name],
                f"VARIABLES[{name}] was modified after index build",
            )

    def test_lambert_ii_extended_transform_reference_and_round_trip(self):
        index = climate_index()
        forward = Transformer.from_crs("EPSG:2154", "EPSG:4326", always_xy=True)
        source = Transformer.from_crs("EPSG:27572", "EPSG:2154", always_xy=True)
        reference_x, reference_y = source.transform(60000.0, 2401000.0)
        first_lon, first_lat = forward.transform(reference_x, reference_y)
        self.assertAlmostEqual(first_lon, -4.9621544336, places=5)
        self.assertAlmostEqual(first_lat, 48.3820570666, places=5)
        reverse = Transformer.from_crs("EPSG:2154", "EPSG:27572", always_xy=True)
        x_hm, y_hm = reverse.transform(reference_x, reference_y)
        self.assertAlmostEqual(x_hm, 60000.0, delta=0.002)
        self.assertAlmostEqual(y_hm, 2401000.0, delta=0.002)

    def test_distance_cutoff_is_inclusive(self):
        index = ClimateIndex(
            cKDTree(np.array([[0.0, 0.0]])),
            np.array([0.0]),
            np.array([0.0]),
            {name: np.array([value]) for name, value in (
                ("precipitation_liquid", 100.0),
                ("precipitation_solid", 50.0),
                ("solar", 200.0),
                ("temperature", 30.0),
            )},
        )
        values, valid, distances = climate_pixels(
            index,
            np.array([0.0, MAX_ASSIGNMENT_DISTANCE_M, MAX_ASSIGNMENT_DISTANCE_M + 0.01]),
            np.zeros(3),
            "precipitation_liquid",
        )
        self.assertEqual(values.tolist(), [100.0, 100.0, 100.0])
        self.assertEqual(valid.tolist(), [True, True, False])
        self.assertAlmostEqual(float(distances[1]), MAX_ASSIGNMENT_DISTANCE_M)

    def test_nearest_query_returns_all_metrics_in_one_lookup(self):
        index = ClimateIndex(
            cKDTree(np.array([[0.0, 0.0]])), np.array([0.0]), np.array([0.0]),
            {name: np.array([i + 1.0]) for i, name in enumerate(VARIABLES)},
        )
        values, valid, _ = climate_pixels(index, np.array([1.0]), np.array([0.0]))
        self.assertEqual(set(values), set(VARIABLES))
        self.assertTrue(valid[0])


class ClimateTileTests(unittest.TestCase):
    @staticmethod
    def _image(**options):
        params = {
            "altitude_active": False,
            "minimum": 500,
            "maximum": 800,
            "railway_active": False,
            "radius_m": 30_000,
            "waterfall_active": False,
            "precipitation_liquid_active": True,
            "precipitation_liquid_min": VARIABLES["precipitation_liquid"]["minimum"],
            "precipitation_liquid_max": VARIABLES["precipitation_liquid"]["maximum"],
        }
        params.update(options)
        payload = render_criteria_tile(5, 16, 11, **params)
        return np.asarray(Image.open(BytesIO(payload)).convert("RGBA"))

    def test_weather_only_is_clipped_to_ign_footprint_and_uses_uniform_green(self):
        image = self._image()
        self.assertGreater(int(np.count_nonzero(image[:, :, 3])), 0)
        visible = image[:, :, 3] > 0
        self.assertTrue(np.all(image[visible] == np.array([229, 57, 53, 128])))
        from rasterio.warp import transform

        web_x, web_y = transform("EPSG:4326", "EPSG:3857", [9.0], [46.0])
        tile_span = (2 * 20_037_508.342789244) / (1 << 5)
        column = int((web_x[0] + 20_037_508.342789244 - 16 * tile_span) / (tile_span / 256))
        row = int((20_037_508.342789244 - 11 * tile_span - web_y[0]) / (tile_span / 256))
        self.assertEqual(int(image[row, column, 3]), 0, "un pixel en Suisse/Italie doit rester transparent")

    def test_weather_value_ranges_reduce_visible_pixels(self):
        all_values = self._image()
        filtered = self._image(
            precipitation_liquid_min=1200.0,
            precipitation_liquid_max=1300.0,
        )
        all_mask = all_values[:, :, 3] > 0
        filtered_mask = filtered[:, :, 3] > 0
        self.assertTrue(np.all(~filtered_mask | all_mask))
        self.assertLess(int(filtered_mask.sum()), int(all_mask.sum()))

    def test_solar_and_temperature_ranges_are_independent_masks(self):
        all_values = self._image()
        for options in (
            {"solar_active": True, "solar_min": 5000.0, "solar_max": 5100.0},
            {"temperature_active": True, "temperature_min": 20.0, "temperature_max": 21.0},
        ):
            filtered = self._image(**options)
            all_mask = all_values[:, :, 3] > 0
            filtered_mask = filtered[:, :, 3] > 0
            self.assertTrue(np.all(~filtered_mask | all_mask))
            self.assertLess(int(filtered_mask.sum()), int(all_mask.sum()))

    def test_all_climate_ranges_intersect_each_other(self):
        full = self._image()
        combined = self._image(
            precipitation_liquid_min=1000.0,
            precipitation_liquid_max=1800.0,
            precipitation_solid_active=True,
            precipitation_solid_min=0.0,
            precipitation_solid_max=500.0,
            solar_active=True,
            solar_min=5000.0,
            solar_max=5100.0,
            temperature_active=True,
            temperature_min=20.0,
            temperature_max=25.0,
        )
        full_mask = full[:, :, 3] > 0
        combined_mask = combined[:, :, 3] > 0
        self.assertTrue(np.all(~combined_mask | full_mask))
        self.assertLess(int(combined_mask.sum()), int(full_mask.sum()))

    def test_weather_intersects_existing_criteria_and_keeps_uniform_green(self):
        weather_only = self._image()
        combined = self._image(altitude_active=True)
        climate_mask = weather_only[:, :, 3] > 0
        combined_mask = combined[:, :, 3] > 0
        self.assertTrue(np.all(~combined_mask | climate_mask))
        self.assertLessEqual(int(combined_mask.sum()), int(climate_mask.sum()))
        self.assertTrue(np.all(combined[combined_mask] == np.array([229, 57, 53, 128])))

    def test_climate_intersects_railway_and_waterfall_masks(self):
        climate_only = self._image()
        for extra in (
            {"railway_active": True},
            {"waterfall_active": True},
            {"altitude_active": True, "railway_active": True, "waterfall_active": True},
        ):
            combined = self._image(**extra)
            combined_mask = combined[:, :, 3] > 0
            climate_mask = climate_only[:, :, 3] > 0
            self.assertTrue(np.all(~combined_mask | climate_mask))
            self.assertTrue(np.all(combined[combined_mask] == np.array([229, 57, 53, 128])))

    def test_inactive_filter_with_out_of_range_values_does_not_block(self):
        """Inactive climate filters with out-of-range values must not cause errors."""
        # precipitation_solid is inactive but has max beyond the VARIABLES maximum
        # (simulates the frontend sending stale/default values)
        image = self._image(
            precipitation_solid_active=False,
            precipitation_solid_min=0.0,
            precipitation_solid_max=9999.0,  # way beyond max
        )
        # Should still produce a valid image (not raise an error)
        self.assertIsNotNone(image)
        self.assertEqual(image.shape, (256, 256, 4))


if __name__ == "__main__":
    unittest.main()
