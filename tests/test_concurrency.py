import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from urllib.request import urlopen

from scripts.serve_local import BoundedRequestHandler, BoundedThreadingHTTPServer
from scripts.single_flight import SingleFlight


class SingleFlightTests(unittest.TestCase):
    def test_identical_calls_share_one_result(self):
        flight = SingleFlight()
        calls = 0
        calls_lock = threading.Lock()
        started = threading.Event()
        release = threading.Event()
        expected = object()
        barrier = threading.Barrier(9)

        def callback():
            nonlocal calls
            with calls_lock:
                calls += 1
            started.set()
            release.wait(5)
            return expected

        def worker():
            barrier.wait()
            return flight.run("same-key", callback)

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(worker) for _ in range(8)]
            barrier.wait()
            self.assertTrue(started.wait(5))
            time.sleep(0.2)
            release.set()
            results = [future.result(5) for future in futures]

        self.assertEqual(calls, 1)
        self.assertTrue(all(result is expected for result in results))

    def test_different_keys_do_not_wait_for_each_other(self):
        flight = SingleFlight()
        release = threading.Event()
        started = threading.Event()

        def slow_callback():
            started.set()
            release.wait(5)
            return "slow"

        with ThreadPoolExecutor(max_workers=2) as pool:
            slow = pool.submit(flight.run, "slow", slow_callback)
            self.assertTrue(started.wait(5))
            fast = pool.submit(flight.run, "fast", lambda: "fast")
            self.assertEqual(fast.result(1), "fast")
            release.set()
            self.assertEqual(slow.result(5), "slow")


class TrackingHandler(BoundedRequestHandler):
    protocol_version = "HTTP/1.1"
    active = 0
    maximum_active = 0
    lock = threading.Lock()

    def do_GET(self):
        with TrackingHandler.lock:
            TrackingHandler.active += 1
            TrackingHandler.maximum_active = max(
                TrackingHandler.maximum_active, TrackingHandler.active,
            )
        try:
            time.sleep(0.15)
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        finally:
            with TrackingHandler.lock:
                TrackingHandler.active -= 1

    def log_message(self, format, *args):
        pass


class BoundedServerTests(unittest.TestCase):
    def setUp(self):
        TrackingHandler.active = 0
        TrackingHandler.maximum_active = 0
        self.server = BoundedThreadingHTTPServer(
            ("127.0.0.1", 0), TrackingHandler, max_workers=2,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_request_threads_are_bounded(self):
        def fetch(_):
            with urlopen(self.url, timeout=10) as response:
                return response.status, response.read()

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(fetch, range(6)))

        self.assertTrue(all(status == 200 and body == b"ok" for status, body in results))
        self.assertLessEqual(TrackingHandler.maximum_active, 2)

    def test_idle_keepalive_connections_do_not_consume_slots(self):
        connections = [
            HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
            for _ in range(2)
        ]
        try:
            for connection in connections:
                connection.request("GET", "/")
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), b"ok")

            third = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
            try:
                third.request("GET", "/")
                response = third.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), b"ok")
            finally:
                third.close()
        finally:
            for connection in connections:
                connection.close()

    def test_worker_count_must_be_positive(self):
        with self.assertRaises(ValueError):
            BoundedThreadingHTTPServer(("127.0.0.1", 0), TrackingHandler, max_workers=0)


if __name__ == "__main__":
    unittest.main()
