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
from xml.sax.saxutils import escape
from zipfile import ZipFile

import numpy as np
from PIL import Image
from pyproj import Transformer
from shapely.geometry import mapping, shape

from scripts.apl_index import AplIndex, build_apl_index
from scripts.apl_tiles import AplTileMasker
from scripts.commune_index import build_commune_index
from scripts.process_apl import SPECIAL_GROUPS, process_file
from scripts.serve_local import RangeFileHandler, render_criteria_tile


def commune_feature(code, name, geometry=None):
    return {
        "type": "Feature",
        "properties": {"code": code, "nom": name},
        "geometry": geometry,
    }


def write_communes(path, features):
    path.write_text(
        json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8"
    )


def write_ods(path, records):
    rows = [[
        "Code commune INSEE", "Libellé", "APL global", "APL 65 ans ou moins",
        "APL 62 ans ou moins", "APL 60 ans ou moins", "Population standardisée", "Population totale",
    ]]
    for record in records:
        rows.append([
            record["code"], record.get("name", record["code"]), record.get("apl"),
            record.get("apl"), record.get("apl62"), record.get("apl62"),
            record.get("weight", 1), record.get("total", 1),
        ])
    xml_rows = []
    for row in rows:
        cells = []
        for value in row:
            if value is None:
                value = ""
            if isinstance(value, (int, float)):
                cells.append(
                    f'<table:table-cell office:value-type="float" office:value="{value}">'
                    f'<text:p>{value}</text:p></table:table-cell>'
                )
            else:
                cells.append(
                    '<table:table-cell office:value-type="string"><text:p>'
                    + escape(str(value)) + '</text:p></table:table-cell>'
                )
        xml_rows.append('<table:table-row>' + ''.join(cells) + '</table:table-row>')
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<office:document-content '
        'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
        '<office:body><office:spreadsheet><table:table table:name="APL 2024">'
        + ''.join(xml_rows)
        + '</table:table></office:spreadsheet></office:body></office:document-content>'
    )
    with ZipFile(path, "w") as archive:
        archive.writestr("content.xml", content)


def source_records():
    records = [{"code": "01001", "name": "Direct", "apl": 2.0, "apl62": 1.0, "weight": 10}]
    for target, codes in SPECIAL_GROUPS.items():
        for code in codes:
            records.append({
                "code": code, "name": target, "apl": 4.0, "apl62": 2.0, "weight": 1,
            })
    records.append({"code": "97101", "name": "Outre-mer", "apl": 8.0, "apl62": 7.0})
    return records


class AplProcessingTests(unittest.TestCase):
    def test_processing_uses_c_and_e_aggregates_and_tracks_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            communes_path = root / "communes.geojson"
            write_communes(communes_path, [
                commune_feature("01001", "Direct"),
                commune_feature("75056", "Paris"),
                commune_feature("13055", "Marseille"),
                commune_feature("69123", "Lyon"),
                commune_feature("55039", "Absent"),
                commune_feature("99999", "Absent aussi"),
            ])
            source = root / "apl.ods"
            write_ods(source, source_records())
            output_dir = root / "processed"
            metadata = process_file(source, output_dir, communes_path)

            with (output_dir / "apl_communes_2024.csv").open(encoding="utf-8", newline="") as file:
                rows = {row["code"]: row for row in csv.DictReader(file, delimiter=";")}
            self.assertEqual(float(rows["01001"]["apl_generalists"]), 2.0)
            self.assertEqual(float(rows["01001"]["apl_generalists_62_or_less"]), 1.0)
            self.assertEqual(float(rows["75056"]["apl_generalists"]), 4.0)
            self.assertEqual(float(rows["75056"]["apl_generalists_62_or_less"]), 2.0)
            self.assertEqual(rows["75056"]["match_method"], "arrondissements_aggregated")
            self.assertEqual(rows["55039"]["apl_generalists"], "")
            self.assertEqual(rows["99999"]["match_method"], "missing")
            self.assertEqual(metadata["base_codes_without_apl"], ["55039", "99999"])
            self.assertEqual(metadata["unmatched_by_reason"], {"non_metropolitan": 1})
            self.assertEqual(metadata["columns"]["global"], "C")
            self.assertEqual(metadata["columns"]["62_or_less"], "E")

    def test_real_processed_contract_and_weighted_means(self):
        output = Path("data/apl/processed/apl_communes_2024.csv")
        metadata = json.loads(Path("data/apl/processed/metadata.json").read_text(encoding="utf-8"))
        with output.open(encoding="utf-8", newline="") as file:
            rows = list(csv.DictReader(file, delimiter=";"))
        self.assertEqual(len(rows), 34746)
        self.assertEqual(metadata["valid_apl_count"], 34736)
        self.assertEqual(metadata["valid_apl_62_count"], 34736)
        self.assertEqual(len(metadata["base_codes_without_apl"]), 10)
        by_code = {row["code"]: row for row in rows}
        self.assertAlmostEqual(float(by_code["75056"]["apl_generalists"]), 5.4966214714)
        self.assertAlmostEqual(float(by_code["75056"]["apl_generalists_62_or_less"]), 4.2062019106)
        self.assertAlmostEqual(metadata["weighted_means"]["source_all"]["apl_generalists"], 3.72164618407559)
        self.assertAlmostEqual(metadata["weighted_means"]["source_all"]["apl_62_or_less"], 2.9072467319496913)
        communes = build_commune_index()
        index = build_apl_index(output, valid_codes=communes.codes)
        self.assertEqual(len(index.codes), 34746)
        self.assertIsNone(index.value_for_code("15031"))


class AplIndexTests(unittest.TestCase):
    def test_inclusive_ranges_column_selection_and_missing_values(self):
        index = AplIndex(
            apl={"A": 2.0, "B": 4.0, "C": None, "D": 8.0},
            apl_62={"A": 1.0, "B": 3.0, "C": None, "D": 9.0},
            codes=("A", "B", "C", "D"),
        )
        self.assertEqual(index.selected_codes(2, 4), frozenset({"A", "B"}))
        self.assertEqual(index.selected_codes(2, 4, under62=True), frozenset({"B"}))
        self.assertEqual(index.selected_codes(0, 10), frozenset({"A", "B", "D"}))
        self.assertFalse(index.has_value("C"))
        for minimum, maximum in ((-0.1, 10), (0, 10.1), (5, 4), (float("nan"), 10), (0, float("inf"))):
            with self.subTest(minimum=minimum, maximum=maximum), self.assertRaises(ValueError):
                index.selected_codes(minimum, maximum)

    def test_index_rejects_duplicate_unknown_and_invalid_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "apl.csv"
            path.write_text(
                "code;apl_generalists;apl_generalists_62_or_less\n"
                "A;2;1\nA;3;2\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "dupliqué"):
                build_apl_index(path, valid_codes={"A"})
            path.write_text(
                "code;apl_generalists;apl_generalists_62_or_less\nB;2;1\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "absent du maillage"):
                build_apl_index(path, valid_codes={"A"})
            path.write_text(
                "code;apl_generalists;apl_generalists_62_or_less\nA;-1;1\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "invalide"):
                build_apl_index(path, valid_codes={"A"})


class AplTileTests(unittest.TestCase):
    @staticmethod
    def synthetic_indexes():
        features = [
            commune_feature("LOW", "Faible", mapping(shape({
                "type": "Polygon",
                "coordinates": [[[2.0, 48.0], [2.1, 48.0], [2.1, 48.1], [2.0, 48.1], [2.0, 48.0]]],
            }))),
            commune_feature("HIGH", "Élevée", mapping(shape({
                "type": "Polygon",
                "coordinates": [[[2.2, 48.0], [2.3, 48.0], [2.3, 48.1], [2.2, 48.1], [2.2, 48.0]]],
            }))),
            commune_feature("NONE", "Sans APL"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "communes.geojson"
            write_communes(path, features)
            communes = build_commune_index(path)
        apl = AplIndex(
            apl={"LOW": 2.0, "HIGH": 8.0, "NONE": None},
            apl_62={"LOW": 1.0, "HIGH": 9.0, "NONE": None},
            codes=("LOW", "HIGH", "NONE"),
        )
        return communes, apl

    def test_mask_uses_inclusive_range_and_selected_column(self):
        communes, apl = self.synthetic_indexes()
        masker = AplTileMasker(communes, apl)
        transformer = Transformer.from_crs("EPSG:2154", "EPSG:3857", always_xy=True)
        low_bounds = transformer.transform_bounds(*communes.geometry_for_code("LOW").bounds)
        high_bounds = transformer.transform_bounds(*communes.geometry_for_code("HIGH").bounds)
        self.assertGreater(int(masker.mask(*low_bounds, 2, 2, size=64).sum()), 0)
        self.assertFalse(masker.mask(*low_bounds, 3, 10, size=64).any())
        self.assertGreater(int(masker.mask(*low_bounds, 0, 2, under62=True, size=64).sum()), 0)
        self.assertGreater(int(masker.mask(*high_bounds, 0, 8, size=64).sum()), 0)
        self.assertFalse(masker.mask(*high_bounds, 0, 8, under62=True, size=64).any())
        selected = masker.mask(*low_bounds, 0, 10, size=64)
        self.assertIs(selected, masker.mask(*low_bounds, 0, 10, size=64))

    def test_real_apl_tile_and_intersections(self):
        common = dict(
            altitude_active=False, minimum=-100, maximum=5000,
            railway_active=False, radius_m=30_000,
        )
        payload = render_criteria_tile(
            5, 16, 11, apl_active=True, apl_min=0, apl_max=10, **common,
        )
        image = np.asarray(Image.open(BytesIO(payload)).convert("RGBA"))
        self.assertGreater(int(np.count_nonzero(image[:, :, 3])), 0)
        visible = image[:, :, 3] > 0
        self.assertTrue(np.all(image[visible] == np.array([229, 57, 53, 128])))

        altitude_options = dict(common, altitude_active=True)
        altitude_only = render_criteria_tile(5, 16, 11, **altitude_options)
        with patch("scripts.serve_local.apl_tile_mask", return_value=np.ones((256, 256), dtype=bool)):
            intersect_all = render_criteria_tile(
                5, 16, 11, apl_active=True, apl_min=0, apl_max=10, **altitude_options,
            )
        self.assertEqual(intersect_all, altitude_only)
        with patch("scripts.serve_local.apl_tile_mask", return_value=np.zeros((256, 256), dtype=bool)):
            intersect_none = render_criteria_tile(
                5, 16, 11, apl_active=True, apl_min=0, apl_max=10, **altitude_options,
            )
        none_image = np.asarray(Image.open(BytesIO(intersect_none)).convert("RGBA"))
        self.assertFalse(none_image[:, :, 3].any())

    def test_inactive_apl_does_not_mask(self):
        with patch("scripts.serve_local.apl_tile_mask") as mask:
            payload = render_criteria_tile(
                5, 16, 11, altitude_active=False, minimum=500, maximum=800,
                railway_active=False, radius_m=30_000,
                apl_active=False, apl_min=9999, apl_max=9999,
            )
        self.assertIsInstance(payload, bytes)
        mask.assert_not_called()


class AplHttpTests(unittest.TestCase):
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

    def test_active_apl_parameters_are_forwarded(self):
        render = self.request(
            "altitude=1&min=500&max=800&railway=0&radius_km=30"
            "&apl_active=1&apl_min=2,5&apl_max=4,75&apl_under62=1"
        )
        self.assertTrue(render.call_args.kwargs["apl_active"])
        self.assertEqual(render.call_args.kwargs["apl_min"], 2.5)
        self.assertEqual(render.call_args.kwargs["apl_max"], 4.75)
        self.assertTrue(render.call_args.kwargs["apl_under62"])

    def test_inactive_out_of_range_apl_is_ignored(self):
        render = self.request(
            "altitude=1&min=500&max=800&railway=0&radius_km=30"
            "&apl_active=0&apl_min=9999&apl_max=9999"
        )
        self.assertFalse(render.call_args.kwargs["apl_active"])
        self.assertEqual(render.call_args.kwargs["apl_min"], 9999.0)

    def test_active_invalid_apl_range_returns_400(self):
        path = (
            "/api/criteria/tiles/5/16/11.png?altitude=1&min=500&max=800&railway=0&radius_km=30"
            "&apl_active=1&apl_min=4&apl_max=2"
        )
        with self.assertRaises(HTTPError) as caught:
            urlopen(self.base_url + path, timeout=10)
        self.assertEqual(caught.exception.code, 400)
        payload = json.loads(caught.exception.read().decode("utf-8"))
        self.assertIn("plage APL invalide", payload["error"])


if __name__ == "__main__":
    unittest.main()
