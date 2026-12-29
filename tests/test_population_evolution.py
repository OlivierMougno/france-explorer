import csv
import json
import statistics
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

import numpy as np
from openpyxl import Workbook
from PIL import Image
from pyproj import Transformer
from shapely.geometry import mapping, shape

from scripts.commune_index import build_commune_index
from scripts.population_evolution_index import (
    PopulationEvolutionIndex,
    build_population_evolution_index,
    population_evolution_index,
)
from scripts.process_population_evolution import process_file
from scripts.serve_local import RangeFileHandler, render_criteria_tile
from scripts.vote_tiles import VoteTileMasker


YEARS = tuple(range(2019, 2026))


def commune_feature(code, name, department="01", geometry=None):
    return {
        "type": "Feature",
        "properties": {"code": code, "nom": name, "departement": department},
        "geometry": geometry,
    }


def write_communes(path, features):
    path.write_text(
        json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8"
    )


def write_workbook(path, records):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "pop_1876_2025"
    for _ in range(4):
        sheet.append(["INSEE test"])
    sheet.append(["Code géographique"])
    sheet.append(["CODGEO", "REG", "DEP", "LIBGEO"] + [f"PMUN{year}" for year in range(2025, 2018, -1)])
    for record in records:
        populations = record["populations"]
        sheet.append([
            record["code"], "00", record["departement"], record["name"],
            *[populations[year] for year in range(2025, 2018, -1)],
        ])
    workbook.save(path)
    workbook.close()


def populations(start=100, end=110):
    values = {year: start for year in YEARS}
    values[2025] = end
    return values


class PopulationProcessingTests(unittest.TestCase):
    def test_cagr_paris_aggregation_missing_and_non_metropolitan_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            communes_path = root / "communes.geojson"
            write_communes(communes_path, [
                commune_feature("01001", "Direct"),
                commune_feature("01002", "Négative"),
                commune_feature("75056", "Paris", "75"),
                commune_feature("55039", "Zéro", "55"),
                commune_feature("99999", "Absent du classeur"),
            ])
            records = [
                {"code": "01001", "departement": "01", "name": "Direct", "populations": populations()},
                {"code": "01002", "departement": "01", "name": "Négative", "populations": populations(end=90)},
                {"code": "55039", "departement": "55", "name": "Zéro", "populations": {year: 0 for year in YEARS}},
                {"code": "97101", "departement": "971", "name": "Outre-mer", "populations": populations()},
            ]
            for number in range(1, 21):
                records.append({
                    "code": f"751{number:02d}", "departement": "75", "name": f"Paris {number}",
                    "populations": populations(start=100, end=200),
                })
            source = root / "insee.xlsx"
            write_workbook(source, records)
            output_dir = root / "processed"
            metadata = process_file(source, output_dir, communes_path)

            with (output_dir / "population_growth_2019_2025.csv").open(encoding="utf-8", newline="") as file:
                rows = {row["code"]: row for row in csv.DictReader(file, delimiter=";")}
            self.assertEqual(set(rows), {"01001", "01002", "75056", "55039", "99999"})
            expected_direct = ((110 / 100) ** (1 / 6) - 1) * 100
            expected_paris = ((200 / 100) ** (1 / 6) - 1) * 100
            self.assertAlmostEqual(float(rows["01001"]["growth_cagr_pct"]), expected_direct, places=8)
            self.assertAlmostEqual(float(rows["75056"]["growth_cagr_pct"]), expected_paris, places=8)
            self.assertEqual(rows["75056"]["match_method"], "paris_arrondissements_aggregated")
            self.assertEqual(rows["55039"]["growth_cagr_pct"], "")
            self.assertEqual(rows["99999"]["match_method"], "missing")
            self.assertEqual(metadata["base_codes_without_population"], ["99999"])
            self.assertEqual(metadata["invalid_population_codes"], ["55039"])
            self.assertEqual(metadata["valid_growth_count"], 3)
            self.assertEqual(metadata["unmatched_by_reason"], {"non_metropolitan": 1})
            self.assertEqual(len(metadata["paris_aggregation"]["source_codes"]), 20)
            valid_values = [float(row["growth_cagr_pct"]) for row in rows.values() if row["growth_cagr_pct"]]
            self.assertAlmostEqual(metadata["median_commune_growth_cagr_pct"], statistics.median(valid_values))

    def test_real_processed_contract_and_median(self):
        output = Path("data/population_evolution/processed/population_growth_2019_2025.csv")
        metadata = json.loads(Path("data/population_evolution/processed/metadata.json").read_text(encoding="utf-8"))
        with output.open(encoding="utf-8", newline="") as file:
            rows = list(csv.DictReader(file, delimiter=";"))
        self.assertEqual(len(rows), 34746)
        self.assertEqual(metadata["valid_growth_count"], 34740)
        self.assertEqual(metadata["invalid_growth_count"], 6)
        self.assertEqual(metadata["unmatched_count"], 112)
        self.assertEqual(metadata["base_codes_without_population"], [])
        self.assertEqual(set(metadata["invalid_population_codes"]), {
            "55039", "55050", "55139", "55189", "55239", "55307",
        })
        self.assertAlmostEqual(metadata["median_commune_growth_cagr_pct"], 0.06699278665, places=8)
        by_code = {row["code"]: row for row in rows}
        self.assertAlmostEqual(float(by_code["01001"]["growth_cagr_pct"]), 2.2258469047, places=8)
        self.assertAlmostEqual(float(by_code["75056"]["growth_cagr_pct"]), -0.5910849250, places=8)
        self.assertEqual(by_code["75056"]["match_method"], "paris_arrondissements_aggregated")
        communes = build_commune_index()
        index = build_population_evolution_index(output, valid_codes=communes.codes)
        self.assertEqual(len(index.values_by_code), 34746)
        self.assertAlmostEqual(index.median, metadata["median_commune_growth_cagr_pct"], places=8)


class PopulationIndexTests(unittest.TestCase):
    def test_strict_threshold_negative_values_missing_and_validation(self):
        index = PopulationEvolutionIndex(
            values_by_code={"A": 2.0, "B": 2.1, "C": None, "D": -1.0},
            codes=("A", "B", "C", "D"), median=0.0, minimum=-1.0, maximum=2.1,
        )
        self.assertEqual(index.selected_codes(2), frozenset({"B"}))
        self.assertEqual(index.selected_codes(-1), frozenset({"A", "B"}))
        self.assertFalse(index.has_value("C"))
        for invalid in (-50.01, 50.01, float("nan"), float("inf")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                index.selected_codes(invalid)

    def test_real_index_is_cached(self):
        first = population_evolution_index()
        self.assertIs(first, population_evolution_index())
        self.assertEqual(len(first.values_by_code), 34746)
        self.assertAlmostEqual(first.median, 0.06699278665, places=8)


class PopulationTileTests(unittest.TestCase):
    @staticmethod
    def synthetic_indexes():
        features = [
            commune_feature("LOW", "Faible", geometry=mapping(shape({
                "type": "Polygon",
                "coordinates": [[[2.0, 48.0], [2.1, 48.0], [2.1, 48.1], [2.0, 48.1], [2.0, 48.0]]],
            }))),
            commune_feature("HIGH", "Forte", geometry=mapping(shape({
                "type": "Polygon",
                "coordinates": [[[2.2, 48.0], [2.3, 48.0], [2.3, 48.1], [2.2, 48.1], [2.2, 48.0]]],
            }))),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "communes.geojson"
            write_communes(path, features)
            communes = build_commune_index(path)
        votes = PopulationEvolutionIndex(
            values_by_code={"LOW": 1.0, "HIGH": 3.0}, codes=("LOW", "HIGH"),
            median=2.0, minimum=1.0, maximum=3.0,
        )
        return communes, votes

    def test_mask_uses_strictly_greater_cagr(self):
        communes, votes = self.synthetic_indexes()
        masker = VoteTileMasker(communes, votes)
        transformer = Transformer.from_crs("EPSG:2154", "EPSG:3857", always_xy=True)
        high_bounds = transformer.transform_bounds(*communes.geometry_for_code("HIGH").bounds)
        low_bounds = transformer.transform_bounds(*communes.geometry_for_code("LOW").bounds)
        self.assertGreater(int(masker.mask(*high_bounds, 2, size=64).sum()), 0)
        self.assertFalse(masker.mask(*high_bounds, 3, size=64).any())
        self.assertFalse(masker.mask(*low_bounds, 2, size=64).any())

    def test_real_population_tile_and_intersections(self):
        common = dict(
            altitude_active=False, minimum=-100, maximum=5000,
            railway_active=False, radius_m=30_000,
        )
        payload = render_criteria_tile(
            5, 16, 11, population_growth_active=True, population_growth_threshold=2, **common,
        )
        image = np.asarray(Image.open(BytesIO(payload)).convert("RGBA"))
        self.assertGreater(int(np.count_nonzero(image[:, :, 3])), 0)
        visible = image[:, :, 3] > 0
        self.assertTrue(np.all(image[visible] == np.array([229, 57, 53, 128])))
        empty = render_criteria_tile(
            5, 16, 11, population_growth_active=True, population_growth_threshold=50, **common,
        )
        self.assertFalse(np.asarray(Image.open(BytesIO(empty)).convert("RGBA"))[:, :, 3].any())

        altitude_options = dict(common, altitude_active=True)
        altitude_only = render_criteria_tile(5, 16, 11, **altitude_options)
        with patch("scripts.serve_local.population_evolution_tile_mask", return_value=np.ones((256, 256), dtype=bool)):
            intersect_all = render_criteria_tile(
                5, 16, 11, population_growth_active=True, population_growth_threshold=2, **altitude_options,
            )
        self.assertEqual(intersect_all, altitude_only)
        with patch("scripts.serve_local.population_evolution_tile_mask", return_value=np.zeros((256, 256), dtype=bool)):
            intersect_none = render_criteria_tile(
                5, 16, 11, population_growth_active=True, population_growth_threshold=2, **altitude_options,
            )
        self.assertFalse(np.asarray(Image.open(BytesIO(intersect_none)).convert("RGBA"))[:, :, 3].any())

    def test_inactive_population_does_not_validate_or_mask(self):
        with patch("scripts.serve_local.population_evolution_tile_mask") as mask:
            payload = render_criteria_tile(
                5, 16, 11, altitude_active=False, minimum=500, maximum=800,
                railway_active=False, radius_m=30_000,
                population_growth_active=False, population_growth_threshold=9999,
            )
        self.assertIsInstance(payload, bytes)
        mask.assert_not_called()


class PopulationHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), RangeFileHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    @staticmethod
    def png_bytes():
        output = BytesIO()
        Image.new("RGBA", (1, 1), (229, 57, 53, 128)).save(output, format="PNG")
        return output.getvalue()

    def request(self, query):
        path = "/api/criteria/tiles/5/16/11.png?" + query
        with patch("scripts.serve_local.render_criteria_tile", return_value=self.png_bytes()) as render:
            with urlopen(self.base_url + path, timeout=10) as response:
                self.assertEqual(response.status, 200)
                response.read()
        return render

    def test_active_population_parameters_are_forwarded(self):
        render = self.request(
            "altitude=1&min=500&max=800&railway=0&radius_km=30"
            "&population_growth_active=1&population_growth_threshold=2"
        )
        self.assertTrue(render.call_args.kwargs["population_growth_active"])
        self.assertEqual(render.call_args.kwargs["population_growth_threshold"], 2.0)

    def test_inactive_invalid_threshold_is_ignored(self):
        render = self.request(
            "altitude=1&min=500&max=800&railway=0&radius_km=30"
            "&population_growth_active=0&population_growth_threshold=9999"
        )
        self.assertFalse(render.call_args.kwargs["population_growth_active"])
        self.assertEqual(render.call_args.kwargs["population_growth_threshold"], 9999.0)

    def test_active_invalid_threshold_returns_400(self):
        path = (
            "/api/criteria/tiles/5/16/11.png?altitude=1&min=500&max=800&railway=0&radius_km=30"
            "&population_growth_active=1&population_growth_threshold=51"
        )
        with self.assertRaises(HTTPError) as caught:
            urlopen(self.base_url + path, timeout=10)
        self.assertEqual(caught.exception.code, 400)
        payload = json.loads(caught.exception.read().decode("utf-8"))
        self.assertIn("seuil de croissance invalide", payload["error"])


if __name__ == "__main__":
    unittest.main()
