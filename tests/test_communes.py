import json
import tempfile
import unittest
from pathlib import Path

from pyproj import Transformer
from shapely.geometry import MultiPolygon, Point, Polygon, mapping, shape

from scripts.commune_index import build_commune_index, commune_index
from scripts.process_communes import process_features


def make_feature(code, name, department, geometry, **properties):
    return {
        "type": "Feature",
        "properties": {
            "code": code,
            "nom": name,
            "departement": department,
            "region": "11",
            **properties,
        },
        "geometry": geometry,
    }


def polygon(coordinates):
    return mapping(Polygon(coordinates))


class CommuneProcessingTests(unittest.TestCase):
    def test_filters_normalizes_and_dissolves_arrondissements(self):
        parent_geometry = polygon([
            (2.2, 48.8), (2.5, 48.8), (2.5, 49.0), (2.2, 49.0), (2.2, 48.8),
        ])
        child_geometry = polygon([
            (2.3, 48.9), (2.4, 48.9), (2.4, 49.0), (2.3, 49.0), (2.3, 48.9),
        ])
        features = [
            make_feature("75056", "Paris", "75", parent_geometry, epci="secret", plm=True),
            make_feature("75101", "Paris 1er Arrondissement", "75", child_geometry, commune="75056"),
            make_feature("75057", "Paris", "75", polygon([
                (3.0, 48.0), (3.1, 48.0), (3.1, 48.1), (3.0, 48.1), (3.0, 48.0),
            ])),
            make_feature("97101", "Outre-mer", "971", parent_geometry),
        ]
        output, details = process_features(features)
        by_code = {feature["properties"]["code"]: feature for feature in output}
        self.assertEqual(set(by_code), {"75056", "75057"})
        self.assertEqual(details["excluded_non_metropolitan_count"], 1)
        self.assertEqual(details["dissolved_arrondissement_count"], 1)
        self.assertEqual(details["output_feature_count"], 2)
        self.assertNotIn("epci", by_code["75056"]["properties"])
        self.assertNotIn("commune", by_code["75056"]["properties"])
        self.assertTrue(shape(by_code["75056"]["geometry"]).covers(shape(child_geometry)))
        self.assertEqual(by_code["75057"]["properties"]["nom"], "Paris")

    def test_degenerate_geometry_is_retained_with_null_and_metadata(self):
        feature = make_feature(
            "39140", "Chêne-Sec", "39",
            {
                "type": "Polygon",
                "coordinates": [[[5.432, 46.861], [5.434, 46.861], [5.431, 46.861], [5.432, 46.861]]],
            },
        )
        output, details = process_features([feature])
        self.assertIsNone(output[0]["geometry"])
        self.assertEqual(output[0]["properties"]["geometry_status"], "invalid_or_degenerate_source")
        self.assertEqual(details["null_geometry_count"], 1)
        self.assertEqual(details["geometry_issues"][0]["code"], "39140")

    def test_invalid_polygon_is_repaired(self):
        feature = make_feature(
            "39999", "Polygone test", "39",
            {
                "type": "Polygon",
                "coordinates": [[[0, 0], [1, 1], [0, 1], [1, 0], [0, 0]]],
            },
        )
        output, details = process_features([feature])
        self.assertIsNotNone(output[0]["geometry"])
        self.assertTrue(shape(output[0]["geometry"]).is_valid)
        self.assertIn("39999", details["geometry_repairs"])


class CommuneIndexTests(unittest.TestCase):
    def test_spatial_queries_holes_overlaps_and_null_features(self):
        large = Polygon([(2, 48), (3, 48), (3, 49), (2, 49), (2, 48)])
        small = Polygon([(2.4, 48.4), (2.5, 48.4), (2.5, 48.5), (2.4, 48.5), (2.4, 48.4)])
        multi = MultiPolygon([
            Polygon([(4, 45), (4.2, 45), (4.2, 45.2), (4, 45.2), (4, 45)]),
            Polygon([(5, 45), (5.2, 45), (5.2, 45.2), (5, 45.2), (5, 45)]),
        ])
        with_hole = Polygon(
            [(6, 45), (7, 45), (7, 46), (6, 46), (6, 45)],
            [[(6.4, 45.4), (6.6, 45.4), (6.6, 45.6), (6.4, 45.6), (6.4, 45.4)]],
        )
        features = [
            make_feature("LARGE", "Large", "75", mapping(large)),
            make_feature("SMALL", "Small", "75", mapping(small)),
            make_feature("MULTI", "Multi", "75", mapping(multi)),
            make_feature("HOLE", "Hole", "75", mapping(with_hole)),
            make_feature("NULL", "Sans polygone", "75", None),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "communes.geojson"
            path.write_text(json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")
            index = build_commune_index(path)

        self.assertEqual(len(index.features), 5)
        self.assertEqual(len(index.geometries), 4)
        self.assertEqual(len(index.codes), 5)
        self.assertIsNone(index.feature_for_code("NULL")["geometry"])
        transformer = Transformer.from_crs("EPSG:4326", "EPSG:2154", always_xy=True)

        def at(lon, lat):
            return index.at_point(*transformer.transform(lon, lat))

        self.assertEqual(at(2.45, 48.45)["properties"]["code"], "SMALL")
        self.assertEqual(at(2.1, 48.1)["properties"]["code"], "LARGE")
        self.assertEqual(at(5.1, 45.1)["properties"]["code"], "MULTI")
        self.assertEqual(at(6.1, 45.1)["properties"]["code"], "HOLE")
        self.assertIsNone(at(6.5, 45.5))
        self.assertIsNone(at(0, 0))


class CommuneRealDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = commune_index()

    def test_processed_contract_and_cached_index(self):
        features = self.index.features
        self.assertEqual(len(features), 34746)
        self.assertEqual(len(self.index.codes), len(features))
        self.assertEqual(len(set(self.index.codes)), len(features))
        self.assertTrue(all("epci" not in (feature.get("properties") or {}) for feature in features))
        self.assertFalse(any(
            (feature.get("properties") or {}).get("departement", "").startswith(("97", "98", "99"))
            for feature in features
        ))
        self.assertEqual(
            {feature["properties"]["code"] for feature in features if feature.get("geometry") is None},
            {"39140", "41284"},
        )
        self.assertIs(self.index, commune_index())
        self.assertEqual(self.index.feature_for_code("39140")["properties"]["nom"], "Chêne-Sec")
        self.assertIn("69193", self.index.projection_repairs)

    def test_known_communes_and_outside_point(self):
        transformer = Transformer.from_crs("EPSG:4326", "EPSG:2154", always_xy=True)
        cases = [
            (2.3522, 48.8566, "75056", "Paris"),
            (4.8357, 45.7640, "69123", "Lyon"),
            (5.38, 43.30, "13055", "Marseille"),
            (9.1, 42.0, "2A031", "Bastelica"),
        ]
        for longitude, latitude, code, name in cases:
            with self.subTest(code=code):
                feature = self.index.at_point(*transformer.transform(longitude, latitude))
                self.assertIsNotNone(feature)
                self.assertEqual(feature["properties"]["code"], code)
                self.assertEqual(feature["properties"]["nom"], name)
        self.assertIsNone(self.index.at_point(*transformer.transform(0, 0)))


if __name__ == "__main__":
    unittest.main()
