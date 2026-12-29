import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.transform import from_origin
from scipy.spatial import cKDTree

from scripts.point_info import calculate_point_info
from scripts.commune_index import commune_index
from scripts.serve_local import (
    ALTITUDE_COG,
    climate_index,
    initialize_spatial_indexes,
    station_features,
    station_tree,
    waterfall_described_tree,
    waterfall_features,
    waterfall_tree,
)
from scripts.weather_index import ClimateIndex, MAX_ASSIGNMENT_DISTANCE_M
from scripts.population_evolution_index import population_evolution_index as get_population_evolution_index
from scripts.vote_index import vote_index as get_vote_index
from scripts.apl_index import apl_index as get_apl_index


class PointInfoCalculationTests(unittest.TestCase):
    def setUp(self):
        self.longitude = 2.3522
        self.latitude = 48.8566
        self.x, self.y = Transformer.from_crs(
            "EPSG:4326", "EPSG:2154", always_xy=True,
        ).transform(self.longitude, self.latitude)
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.altitude_path = Path(self.temporary_directory.name) / "altitude.tif"
        with rasterio.open(
            self.altitude_path,
            "w",
            driver="GTiff",
            height=1,
            width=1,
            count=1,
            dtype="float32",
            crs="EPSG:2154",
            transform=from_origin(self.x - 125, self.y + 125, 250, 250),
            nodata=-99999,
        ) as target:
            target.write(np.array([[123.4]], dtype=np.float32), 1)

        self.station_features = [
            {"properties": {"libelle": "Gare Test"}},
            {"properties": {"libelle": "Autre gare"}},
        ]
        self.station_tree = cKDTree(np.array([
            [self.x, self.y],
            [self.x + 1000, self.y],
        ]))
        self.waterfall_features = [
            {"properties": {"name": "Cascade Test", "height_m": 12.5}},
            {"properties": {"name": None, "height_m": None}},
        ]
        self.waterfall_tree = cKDTree(np.array([
            [self.x + 3000, self.y],
            [self.x, self.y + 4000],
        ]))

    def tearDown(self):
        self.temporary_directory.cleanup()

    def make_climate_index(self, distance=0.0):
        return ClimateIndex(
            cKDTree(np.array([[self.x + distance, self.y]])),
            np.array([self.x + distance]),
            np.array([self.y]),
            {
                "precipitation_liquid": np.array([100.0]),
                "precipitation_solid": np.array([20.0]),
                "solar": np.array([4000.0]),
                "temperature": np.array([35.0]),
            },
        )

    def calculate(
        self, *, in_france=True, climate_index=None, commune_index=None,
        vote_index=None, population_evolution_index=None, apl_index=None,
        apl_under62=False,
    ):
        with patch("scripts.point_info._point_in_france", return_value=in_france):
            return calculate_point_info(
                self.longitude,
                self.latitude,
                altitude_path=self.altitude_path,
                station_index=self.station_tree,
                station_features=self.station_features,
                waterfall_index=self.waterfall_tree,
                waterfall_features=self.waterfall_features,
                climate_index=climate_index or self.make_climate_index(),
                commune_index=commune_index,
                vote_index=vote_index,
                population_evolution_index=population_evolution_index,
                apl_index=apl_index,
                apl_under62=apl_under62,
            )

    def test_returns_requested_values_and_nearest_metadata(self):
        result = self.calculate()
        self.assertTrue(result["in_france"])
        self.assertAlmostEqual(result["altitude_m"], 123.4, places=3)
        self.assertEqual(result["nearest_station"]["name"], "Gare Test")
        self.assertEqual(result["nearest_station"]["distance_m"], 0.0)
        self.assertEqual(result["nearest_waterfall"]["name"], "Cascade Test")
        self.assertEqual(result["nearest_waterfall"]["height_m"], 12.5)
        self.assertEqual(result["nearest_waterfall"]["distance_m"], 3000.0)
        self.assertTrue(result["climate"]["available"])
        self.assertEqual(result["climate"]["precipitation_liquid_mm_per_year"], 100.0)
        self.assertEqual(result["climate"]["precipitation_solid_mm_per_year"], 20.0)
        self.assertEqual(result["climate"]["solar_MJ_m2_per_year"], 4000.0)
        self.assertEqual(result["climate"]["temperature_max_2021_2025_C"], 35.0)

    def test_extreme_right_score_uses_clicked_commune(self):
        commune_index = Mock()
        commune_index.at_point.return_value = {
            "properties": {"code": "75056", "nom": "Paris"},
        }
        vote_index = Mock()
        vote_index.value_for_code.return_value = 10.7057848010
        result = self.calculate(commune_index=commune_index, vote_index=vote_index)
        self.assertEqual(result["commune"], {"code": "75056", "nom": "Paris"})
        self.assertAlmostEqual(result["extreme_right_pct"], 10.7057848010)
        vote_index.value_for_code.assert_called_once_with("75056")

    def test_population_growth_uses_clicked_commune(self):
        commune_index = Mock()
        commune_index.at_point.return_value = {
            "properties": {"code": "75056", "nom": "Paris"},
        }
        population_index = Mock()
        population_index.value_for_code.return_value = -0.5910849250
        result = self.calculate(
            commune_index=commune_index,
            population_evolution_index=population_index,
        )
        self.assertAlmostEqual(result["population_growth_pct"], -0.5910849250)
        population_index.value_for_code.assert_called_once_with("75056")

    def test_apl_uses_selected_column_and_missing_values(self):
        commune_index = Mock()
        commune_index.at_point.return_value = {
            "properties": {"code": "75056", "nom": "Paris"},
        }
        apl_index = Mock()
        apl_index.value_for_code.side_effect = [5.4966214714, 4.2062019106]
        global_result = self.calculate(commune_index=commune_index, apl_index=apl_index)
        under62_result = self.calculate(
            commune_index=commune_index, apl_index=apl_index, apl_under62=True,
        )
        self.assertEqual(global_result["apl_variable"], "global")
        self.assertAlmostEqual(global_result["apl_value"], 5.4966214714)
        self.assertEqual(under62_result["apl_variable"], "62_or_less")
        self.assertAlmostEqual(under62_result["apl_value"], 4.2062019106)
        self.assertEqual(
            apl_index.value_for_code.call_args_list,
            [call("75056", under62=False), call("75056", under62=True)],
        )

    def test_missing_waterfall_name_and_height_are_null(self):
        self.waterfall_features[0]["properties"] = {
            "name": "  ", "height_m": "not-a-number",
        }
        result = self.calculate()
        self.assertIsNone(result["nearest_waterfall"]["name"])
        self.assertIsNone(result["nearest_waterfall"]["height_m"])

    def test_climate_is_unavailable_outside_france(self):
        result = self.calculate(in_france=False)
        self.assertFalse(result["in_france"])
        self.assertFalse(result["climate"]["available"])
        self.assertIsNone(result["climate"]["precipitation_liquid_mm_per_year"])
        self.assertIsNone(result["climate"]["temperature_max_2021_2025_C"])

    def test_climate_distance_cutoff_is_respected(self):
        result = self.calculate(
            climate_index=self.make_climate_index(MAX_ASSIGNMENT_DISTANCE_M + 1),
        )
        self.assertFalse(result["climate"]["available"])
        self.assertIsNone(result["climate"]["solar_MJ_m2_per_year"])

    def test_invalid_coordinates_are_rejected_before_spatial_queries(self):
        with self.assertRaises(ValueError):
            calculate_point_info(
                float("nan"),
                self.latitude,
                altitude_path=self.altitude_path,
                station_index=None,
                station_features=[],
                waterfall_index=None,
                waterfall_features=[],
                climate_index=None,
            )


class PointInfoRealDataTests(unittest.TestCase):
    def test_processed_metadata_aligns_with_cached_indexes(self):
        initialize_spatial_indexes()
        self.assertEqual(len(station_features()), station_tree().n)
        self.assertEqual(len(waterfall_features()), waterfall_tree().n)
        self.assertEqual(
            len(waterfall_features(True)), waterfall_described_tree().n,
        )

    def test_paris_point_returns_names_distances_and_climate(self):
        result = calculate_point_info(
            2.3522,
            48.8566,
            altitude_path=ALTITUDE_COG,
            station_index=station_tree(),
            station_features=station_features(),
            waterfall_index=waterfall_described_tree(),
            waterfall_features=waterfall_features(True),
            climate_index=climate_index(),
            commune_index=commune_index(),
            vote_index=get_vote_index(),
            population_evolution_index=get_population_evolution_index(),
            apl_index=get_apl_index(),
        )
        self.assertTrue(result["in_france"])
        self.assertEqual(result["commune"], {"code": "75056", "nom": "Paris"})
        self.assertAlmostEqual(result["extreme_right_pct"], 10.7057848010)
        self.assertAlmostEqual(result["population_growth_pct"], -0.5910849250)
        self.assertEqual(result["apl_variable"], "global")
        self.assertAlmostEqual(result["apl_value"], 5.4966214714)
        self.assertIsNotNone(result["altitude_m"])
        self.assertTrue(result["climate"]["available"])
        self.assertTrue(result["nearest_station"]["name"])
        self.assertGreaterEqual(result["nearest_station"]["distance_m"], 0)
        self.assertIn("name", result["nearest_waterfall"])
        self.assertIn("height_m", result["nearest_waterfall"])
        self.assertGreaterEqual(result["nearest_waterfall"]["distance_m"], 0)

    def test_outside_france_has_no_climate_values(self):
        result = calculate_point_info(
            0.0,
            0.0,
            altitude_path=ALTITUDE_COG,
            station_index=station_tree(),
            station_features=station_features(),
            waterfall_index=waterfall_tree(),
            waterfall_features=waterfall_features(),
            climate_index=climate_index(),
            commune_index=commune_index(),
        )
        self.assertFalse(result["in_france"])
        self.assertIsNone(result["commune"])
        self.assertFalse(result["climate"]["available"])
        self.assertIsNone(result["climate"]["precipitation_solid_mm_per_year"])


if __name__ == "__main__":
    unittest.main()
