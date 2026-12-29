import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import urlopen

from scripts.serve_local import RangeFileHandler


class HttpErrorResponseTests(unittest.TestCase):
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

    def test_unicode_tile_errors_are_utf8_json_responses(self):
        paths = (
            "/api/altitude/tiles/5/16/11.png?min=900&max=800",
            "/api/criteria/tiles/5/16/11.png?altitude=1&min=900&max=800&railway=0&radius_km=15",
        )
        for path in paths:
            with self.subTest(path=path):
                with self.assertRaises(HTTPError) as caught:
                    urlopen(self.base_url + path, timeout=10)
                error = caught.exception
                self.assertEqual(error.code, 400)
                self.assertEqual(error.headers.get_content_type(), "application/json")
                payload = json.loads(error.read().decode("utf-8"))
                self.assertIn("d’altitude", payload["error"])

    def test_favicon_is_served_as_valid_ico(self):
        with urlopen(self.base_url + "/favicon.ico", timeout=10) as response:
            self.assertEqual(response.status, 200)
            self.assertIn(
                response.headers.get_content_type(),
                {"image/x-icon", "image/vnd.microsoft.icon"},
            )
            body = response.read()
        self.assertEqual(body[:4], b"\x00\x00\x01\x00")


if __name__ == "__main__":
    unittest.main()
