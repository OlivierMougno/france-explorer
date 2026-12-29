import unittest
from io import BytesIO

import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

from scripts.process_railways import process
from scripts.serve_local import (
    RAILWAY_STATIONS,
    railway_distance_mask,
    render_criteria_tile,
    station_tree,
)


class RailwayProcessingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stations, cls.details = process()

    def test_selection_and_deduplication_counts(self):
        self.assertEqual(self.details["metadata"]["traveller_record_count"], 3279)
        self.assertEqual(len(self.stations), 2950)
        ids = [feature["properties"]["idgaia"] for feature in self.stations]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(feature["properties"]["voyageurs"] == "O" for feature in self.stations))

    def test_freight_stations_are_retained(self):
        with_freight = [
            feature for feature in self.stations
            if feature["properties"]["fret"] == "O"
        ]
        self.assertEqual(len(with_freight), 844)
        self.assertEqual(self.details["metadata"]["source_traveller_records_with_freight"], 1018)

    def test_dispersion_is_reported_without_dropping_stations(self):
        rows = self.details["dispersion_rows"]
        flagged = [row for row in rows if row["dispersion_flag"]]
        self.assertEqual(len(flagged), 56)
        self.assertEqual(len(rows), len(self.stations))
        auneau = next(row for row in rows if row["libelle"] == "Auneau")
        self.assertGreater(auneau["coordinate_span_m"], 1700)

    def test_commune_conflicts_are_retained(self):
        mantes_station = next(
            feature for feature in self.stations
            if feature["properties"]["libelle"] == "Mantes-Station"
        )
        self.assertEqual(
            set(mantes_station["properties"]["communes"]),
            {"MANTES-LA-JOLIE", "MANTES-LA-VILLE"},
        )

    def test_cleaned_data_exists_for_server_index(self):
        self.assertTrue(RAILWAY_STATIONS.is_file())
        self.assertEqual(len(station_tree().data), 2950)


class RailwayDistanceTests(unittest.TestCase):
    def test_distance_is_inclusive_for_supported_radii(self):
        for radius_km in (5, 30, 150):
            radius_m = radius_km * 1000
            tree = cKDTree(np.array([[0.0, 0.0]]))
            result = railway_distance_mask(
                tree,
                np.array([0.0, radius_m, radius_m + 0.01]),
                np.zeros(3),
                radius_m,
            )
            self.assertEqual(result.tolist(), [True, True, False])

    def test_known_station_representatives_are_indexed_at_zero_distance(self):
        tree = station_tree()
        for name in ("Auneau", "Marseille-St-Charles", "Bordeaux-St-Jean"):
            station = next(
                feature for feature in self._stations()
                if feature["properties"]["libelle"] == name
            )
            properties = station["properties"]
            distance, _ = tree.query([[properties["x_l93"], properties["y_l93"]]], k=1, p=2)
            self.assertAlmostEqual(float(distance[0]), 0.0, places=6)

    @staticmethod
    def _stations():
        import json

        with RAILWAY_STATIONS.open(encoding="utf-8") as file:
            return json.load(file)["features"]

    def test_proximity_tiles_and_intersection(self):
        def green_count(**options):
            payload = render_criteria_tile(5, 16, 11, **options)
            image = np.asarray(Image.open(BytesIO(payload)).convert("RGBA"))
            return int(np.count_nonzero(image[:, :, 3]))

        base = {
            "altitude_active": False,
            "minimum": 500,
            "maximum": 800,
            "railway_active": True,
        }
        counts = [
            green_count(**base, radius_m=radius_km * 1000)
            for radius_km in (5, 30, 150)
        ]
        self.assertLessEqual(counts[0], counts[1])
        self.assertLessEqual(counts[1], counts[2])

        railway_30 = green_count(**base, radius_m=30_000)
        altitude_only = green_count(
            altitude_active=True, minimum=500, maximum=800,
            railway_active=False, radius_m=30_000,
        )
        intersection = green_count(
            altitude_active=True, minimum=500, maximum=800,
            railway_active=True, radius_m=30_000,
        )
        self.assertLessEqual(intersection, railway_30)
        self.assertLessEqual(intersection, altitude_only)
        self.assertGreater(intersection, 0)

    def test_tiles_outside_the_raster_are_transparent(self):
        payload = render_criteria_tile(
            5, 0, 0,
            altitude_active=False,
            minimum=500,
            maximum=800,
            railway_active=True,
            radius_m=30_000,
        )
        image = np.asarray(Image.open(BytesIO(payload)).convert("RGBA"))
        self.assertTrue(np.all(image[:, :, 3] == 0))


if __name__ == "__main__":
    unittest.main()
