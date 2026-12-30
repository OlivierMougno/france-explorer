import csv
import json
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
from PIL import Image
from pyproj import Transformer
from shapely.geometry import mapping, shape

from scripts.commune_index import build_commune_index
from scripts.process_vote import process_file
from scripts.serve_local import RangeFileHandler, render_criteria_tile
from scripts.vote_index import VoteIndex, build_vote_index
from scripts.vote_tiles import VoteTileMasker


def commune_feature(code, name, department="01", geometry=None):
    if geometry is None:
        geometry = mapping(shape({
            "type": "Polygon",
            "coordinates": [[[0.0, 0.0], [0.01, 0.0], [0.01, 0.01], [0.0, 0.01], [0.0, 0.0]]],
        }))
    return {
        "type": "Feature",
        "properties": {"code": code, "nom": name, "departement": department},
        "geometry": geometry,
    }


def write_vote_csv(path, rows):
    fields = [
        "Code commune", "Code département", "Libellé commune", "Exprimés",
        "Nuance candidat 1", "Voix 1", "Nuance candidat 2", "Voix 2",
        "Nuance candidat 3", "Voix 3",
    ]
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields, delimiter=";")
        writer.writeheader()
        writer.writerows(rows)


def vote_row(code, department, name, expressed, nuances):
    row = {
        "Code commune": code,
        "Code département": department,
        "Libellé commune": name,
        "Exprimés": str(expressed),
    }
    for number in (1, 2, 3):
        row[f"Nuance candidat {number}"] = ""
        row[f"Voix {number}"] = "0"
    for number, (nuance, votes) in enumerate(nuances, start=1):
        row[f"Nuance candidat {number}"] = nuance
        row[f"Voix {number}"] = str(votes)
    return row


class VoteProcessingTests(unittest.TestCase):
    def test_processing_normalizes_codes_sums_parties_and_tracks_exclusions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            communes_path = root / "communes.geojson"
            features = [
                commune_feature("01001", "Ain Direct"),
                commune_feature("01002", "Ain Normalisé"),
                commune_feature("12218", "Fallback", department="12"),
                commune_feature("01003", "Sans vote"),
                commune_feature("01004", "Zéro exprimés"),
            ]
            communes_path.write_text(
                json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8"
            )
            source = root / "vote.csv"
            write_vote_csv(source, [
                vote_row("01001", "1", "Ain Direct", 200, [("RN", 30), ("EXD", 10), ("LO", 160)]),
                vote_row("1002", "1", "Ain Normalisé", 100, [("RN", 20), ("UXD", 10), ("", 70)]),
                vote_row("12076", "12", "Fallback", 50, [("EXD", 25), ("", 25)]),
                vote_row("01004", "1", "Zéro exprimés", 0, [("RN", 0)]),
                vote_row("99001", "971", "Outre-mer", 100, [("RN", 50)]),
                vote_row("01999", "1", "Inconnu", 100, [("RN", 50)]),
            ])
            output_dir = root / "processed"
            metadata = process_file(source, output_dir, communes_path)

            with (output_dir / "legislatives_2024_rn_exd.csv").open(encoding="utf-8", newline="") as file:
                rows = {row["code"]: row for row in csv.DictReader(file, delimiter=";")}
            self.assertEqual(set(rows), {"01001", "01002", "01004", "12218"})
            self.assertAlmostEqual(float(rows["01001"]["rn_exd_pct_expresses"]), 20.0)
            self.assertEqual(rows["01001"]["match_method"], "direct")
            self.assertAlmostEqual(float(rows["01002"]["rn_exd_pct_expresses"]), 30.0)
            self.assertEqual(rows["01002"]["match_method"], "normalized_code")
            self.assertAlmostEqual(float(rows["12218"]["rn_exd_pct_expresses"]), 50.0)
            self.assertEqual(rows["12218"]["match_method"], "name_fallback")
            self.assertEqual(rows["01004"]["rn_exd_pct_expresses"], "")
            self.assertEqual(metadata["base_codes_without_vote"], ["01003"])
            self.assertEqual(metadata["unmatched_by_reason"], {
                "no_commune_match": 1,
                "non_metropolitan": 1,
            })
            self.assertEqual(metadata["zero_expressed_rows"], 1)
            self.assertEqual(metadata["included_nuances"], ["EXD", "RN", "UXD"])
            self.assertEqual(metadata["uxd_occurrences"], 1)
            self.assertEqual(metadata["rows_with_uxd"], 1)

    def test_real_processed_data_matches_commune_mesh(self):
        output = Path("data/vote/processed/legislatives_2024_rn_exd.csv")
        metadata = json.loads(Path("data/vote/processed/metadata.json").read_text(encoding="utf-8"))
        communes = build_commune_index()
        index = build_vote_index(output, valid_codes=communes.codes)
        self.assertEqual(len(index.values_by_code), 34736)
        self.assertEqual(len(communes.codes), 34746)
        self.assertEqual(set(communes.codes).difference(index.values_by_code), set(metadata["base_codes_without_vote"]))
        self.assertEqual(len(metadata["base_codes_without_vote"]), 10)
        self.assertIsNone(index.value_for_code("79244"))
        self.assertAlmostEqual(index.value_for_code("01001"), 54.2016806723, places=8)
        self.assertEqual(metadata["included_nuances"], ["EXD", "RN", "UXD"])
        self.assertEqual(metadata["uxd_occurrences"], 3786)

    def test_uxd_contributes_to_real_commune_scores(self):
        index = build_vote_index()
        expected = {
            "36184": 41.7582417582,  # Saint-Chartier
            "23168": 27.2517321016,  # Sardent
            "23251": 38.4615384615,  # Tardes
            "23176": 31.0464611376,  # La Souterraine
        }
        for code, value in expected.items():
            with self.subTest(code=code):
                self.assertAlmostEqual(index.value_for_code(code), value, places=8)


class VoteIndexTests(unittest.TestCase):
    def test_strict_threshold_missing_values_and_validation(self):
        index = VoteIndex(
            values_by_code={"A": 5.0, "B": 10.0, "C": None, "D": 100.0},
            codes=("A", "B", "C", "D"),
        )
        self.assertEqual(index.selected_codes(10), frozenset({"A"}))
        self.assertEqual(index.selected_codes(0), frozenset())
        self.assertEqual(index.selected_codes(100), frozenset({"A", "B"}))
        self.assertFalse(index.has_value("C"))
        self.assertFalse(index.has_value("MISSING"))
        for invalid in (-0.01, 100.01, float("nan"), float("inf")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                index.selected_codes(invalid)

    def test_index_rejects_unknown_duplicate_and_invalid_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "votes.csv"
            path.write_text(
                "code;rn_exd_pct_expresses;source_code;match_method\n"
                "A;10.0;x;direct\nA;20.0;y;direct\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "dupliqué"):
                build_vote_index(path, valid_codes={"A"})
            path.write_text(
                "code;rn_exd_pct_expresses\nB;10.0\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "absent du maillage"):
                build_vote_index(path, valid_codes={"A"})
            path.write_text(
                "code;rn_exd_pct_expresses\nA;101\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "invalide"):
                build_vote_index(path, valid_codes={"A"})

    def test_real_index_is_cached(self):
        from scripts.vote_index import vote_index

        first = vote_index()
        self.assertIs(first, vote_index())
        self.assertEqual(len(first.values_by_code), 34736)
        self.assertEqual(len(first.selected_codes(0)), 0)
        self.assertEqual(len(first.selected_codes(10)), 195)
        self.assertEqual(len(first.selected_codes(100)), 34734)


class VoteTileTests(unittest.TestCase):
    @staticmethod
    def synthetic_indexes():
        features = [
            commune_feature("LOW", "Faible", geometry=mapping(shape({
                "type": "Polygon",
                "coordinates": [[[2.0, 48.0], [2.1, 48.0], [2.1, 48.1], [2.0, 48.1], [2.0, 48.0]]],
            }))),
            commune_feature("HIGH", "Élevée", geometry=mapping(shape({
                "type": "Polygon",
                "coordinates": [[[2.2, 48.0], [2.3, 48.0], [2.3, 48.1], [2.2, 48.1], [2.2, 48.0]]],
            }))),
            commune_feature("NONE", "Sans vote"),
        ]
        features[2]["geometry"] = None
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "communes.geojson"
            path.write_text(json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")
            communes = build_commune_index(path)
        votes = VoteIndex(
            values_by_code={"LOW": 5.0, "HIGH": 20.0, "NONE": None},
            codes=("LOW", "HIGH", "NONE"),
        )
        return communes, votes

    def test_mask_rasterizes_only_selected_communes(self):
        communes, votes = self.synthetic_indexes()
        masker = VoteTileMasker(communes, votes)
        geometry = communes.geometry_for_code("LOW")
        transformer = Transformer.from_crs("EPSG:2154", "EPSG:3857", always_xy=True)
        left, bottom, right, top = transformer.transform_bounds(*geometry.bounds)
        selected = masker.mask(left, bottom, right, top, 10, size=64)
        excluded = masker.mask(left, bottom, right, top, 5, size=64)
        self.assertEqual(selected.shape, (64, 64))
        self.assertGreater(int(np.count_nonzero(selected)), 0)
        self.assertFalse(excluded.any(), "seuil strict : 5 % ne doit pas sélectionner 5 %")
        self.assertIs(selected, masker.mask(left, bottom, right, top, 10, size=64))

    def test_real_vote_only_tile_and_intersections(self):
        common = dict(
            altitude_active=False,
            minimum=-100,
            maximum=5000,
            railway_active=False,
            radius_m=30_000,
        )
        vote_only = render_criteria_tile(5, 16, 11, vote_active=True, vote_max=10, **common)
        image = np.asarray(Image.open(BytesIO(vote_only)).convert("RGBA"))
        self.assertGreater(int(np.count_nonzero(image[:, :, 3])), 0)
        visible = image[:, :, 3] > 0
        self.assertTrue(np.all(image[visible] == np.array([229, 57, 53, 128])))

        empty = render_criteria_tile(5, 16, 11, vote_active=True, vote_max=0, **common)
        empty_image = np.asarray(Image.open(BytesIO(empty)).convert("RGBA"))
        self.assertFalse(empty_image[:, :, 3].any())

        altitude_options = dict(common, altitude_active=True)
        altitude_only = render_criteria_tile(5, 16, 11, **altitude_options)
        with patch("scripts.serve_local.vote_tile_mask", return_value=np.ones((256, 256), dtype=bool)):
            intersect_all = render_criteria_tile(5, 16, 11, vote_active=True, vote_max=10, **altitude_options)
        self.assertEqual(intersect_all, altitude_only)
        with patch("scripts.serve_local.vote_tile_mask", return_value=np.zeros((256, 256), dtype=bool)):
            intersect_none = render_criteria_tile(5, 16, 11, vote_active=True, vote_max=10, **altitude_options)
        none_image = np.asarray(Image.open(BytesIO(intersect_none)).convert("RGBA"))
        self.assertFalse(none_image[:, :, 3].any())

    def test_inactive_vote_does_not_validate_or_restrict(self):
        with patch("scripts.serve_local.vote_tile_mask") as mask:
            payload = render_criteria_tile(
                5, 16, 11,
                altitude_active=False,
                minimum=500,
                maximum=800,
                railway_active=False,
                radius_m=30_000,
                vote_active=False,
                vote_max=9999,
            )
        self.assertIsInstance(payload, bytes)
        mask.assert_not_called()


class VoteHttpTests(unittest.TestCase):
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
                self.assertEqual(response.headers.get_content_type(), "image/png")
                self.assertEqual(response.headers.get("Cache-Control"), "private, max-age=3600")
                response.read()
        return render

    def test_active_vote_parameters_are_forwarded(self):
        render = self.request(
            "altitude=1&min=500&max=800&railway=0&radius_km=30&vote_active=1&vote_max=10"
        )
        self.assertTrue(render.call_args.kwargs["vote_active"])
        self.assertEqual(render.call_args.kwargs["vote_max"], 10.0)

    def test_inactive_invalid_vote_max_is_ignored(self):
        render = self.request(
            "altitude=1&min=500&max=800&railway=0&radius_km=30&vote_active=0&vote_max=9999"
        )
        self.assertFalse(render.call_args.kwargs["vote_active"])
        self.assertEqual(render.call_args.kwargs["vote_max"], 9999.0)

    def test_active_invalid_vote_max_returns_400(self):
        path = (
            "/api/criteria/tiles/5/16/11.png?altitude=1&min=500&max=800"
            "&railway=0&radius_km=30&vote_active=1&vote_max=101"
        )
        with self.assertRaises(HTTPError) as caught:
            urlopen(self.base_url + path, timeout=10)
        self.assertEqual(caught.exception.code, 400)
        payload = json.loads(caught.exception.read().decode("utf-8"))
        self.assertIn("maximum de vote invalide", payload["error"])


if __name__ == "__main__":
    unittest.main()
