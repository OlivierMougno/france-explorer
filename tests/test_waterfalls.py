import json
import unittest
from io import BytesIO

import numpy as np
from PIL import Image
from rasterio.warp import transform
from scipy.spatial import cKDTree

from scripts.serve_local import (
    WATERFALLS,
    initialize_spatial_indexes,
    render_criteria_tile,
    waterfall_distance_mask,
    waterfall_described_tree,
    waterfall_tree,
)


class WaterfallSpatialIndexTests(unittest.TestCase):
    def test_index_is_built_once_and_contains_all_source_points(self):
        initialize_spatial_indexes()
        first = waterfall_tree()
        second = waterfall_tree()
        self.assertIs(first, second)
        self.assertEqual(first.n, 2783)
        self.assertEqual(waterfall_described_tree().n, 1187)
        self.assertIs(waterfall_described_tree(), waterfall_described_tree())

    def test_described_only_count_uses_processed_geojson(self):
        with WATERFALLS.open(encoding="utf-8") as file:
            features = json.load(file)["features"]
        described = [
            feature for feature in features
            if (feature["properties"].get("name") and str(feature["properties"].get("name")).strip())
            or feature["properties"].get("height_m") is not None
        ]
        self.assertEqual(len(features), 2783)
        self.assertEqual(len(described), 1187)

    def test_source_coordinate_is_projected_to_metric_index(self):
        with WATERFALLS.open(encoding="utf-8") as file:
            feature = json.load(file)["features"][0]
        longitude, latitude = feature["geometry"]["coordinates"][:2]
        x_l93, y_l93 = transform(
            "EPSG:4326", "EPSG:2154", [longitude], [latitude],
        )
        distance, _ = waterfall_tree().query([[x_l93[0], y_l93[0]]], k=1, p=2)
        self.assertAlmostEqual(float(distance[0]), 0.0, places=5)

    def test_radius_is_inclusive_for_minimum_default_and_maximum(self):
        tree = cKDTree(np.array([[0.0, 0.0]]))
        for radius_km in (1, 30, 50):
            radius_m = radius_km * 1000
            result = waterfall_distance_mask(
                tree,
                np.array([0.0, radius_m, radius_m + 0.01]),
                np.zeros(3),
                radius_m,
            )
            self.assertEqual(result.tolist(), [True, True, False])

    def test_waterfall_tiles_are_intersected_with_altitude(self):
        def visible_pixels(*, altitude_active):
            payload = render_criteria_tile(
                5, 16, 11,
                altitude_active=altitude_active,
                minimum=500,
                maximum=800,
                railway_active=False,
                radius_m=30_000,
                waterfall_active=True,
                waterfall_radius_m=50_000,
            )
            image = np.asarray(Image.open(BytesIO(payload)).convert("RGBA"))
            return image[:, :, 3] > 0

        waterfall_mask = visible_pixels(altitude_active=False)
        intersection = visible_pixels(altitude_active=True)
        self.assertGreater(int(waterfall_mask.sum()), 0)
        self.assertTrue(np.all(~intersection | waterfall_mask))
        self.assertLessEqual(int(intersection.sum()), int(waterfall_mask.sum()))

    def test_described_only_mask_is_subset_of_all_cascades(self):
        def visible_pixels(described_only):
            payload = render_criteria_tile(
                5, 16, 11,
                altitude_active=False,
                minimum=500,
                maximum=800,
                railway_active=False,
                radius_m=30_000,
                waterfall_active=True,
                waterfall_radius_m=50_000,
                waterfall_described_only=described_only,
            )
            image = np.asarray(Image.open(BytesIO(payload)).convert("RGBA"))
            return image[:, :, 3] > 0

        all_cascades = visible_pixels(False)
        described_cascades = visible_pixels(True)
        self.assertGreater(int(described_cascades.sum()), 0)
        self.assertTrue(np.all(~described_cascades | all_cascades))


if __name__ == "__main__":
    unittest.main()
