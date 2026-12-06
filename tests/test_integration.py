"""Actual XLSX parsing and the local web interface; all Google Maps calls are mocked offline."""

import base64
import http.client
import io
import json
import os
import pathlib
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from test_routing import BASE, FakeMaps, frame

from tyre_route_optimizer import domain, server, spreadsheet

SETTINGS = {
    "depot_name": "Test Depot",
    "depot_address": "Synthetic depot for offline tests",
    "max_days": 1,
    "max_minutes": 60,
    "buffer_minutes": 0,
    "search_seconds": 1,
}


def workbook_bytes(**changes):
    output = io.BytesIO()
    frame(**changes).to_excel(output, index=False)
    return output.getvalue()


def workbook_addresses(workbook):
    return spreadsheet.load_pickups(
        io.BytesIO(workbook), depot_name="Test Depot", depot_address=SETTINGS["depot_address"]
    )["addresses"]


class WorkbookConversionTests(unittest.TestCase):
    def test_decimal_service_minutes_load_as_exact_integer_seconds(self):
        with tempfile.TemporaryDirectory(dir=BASE) as directory:
            path = pathlib.Path(directory) / "decimal-service.xlsx"
            frame(Quantity=4, ServiceTime=5.5).to_excel(path, index=False)
            loaded = spreadsheet.load_pickups(path)
            self.assertEqual(loaded["quantities"], [0, 4])
            self.assertEqual(loaded["service_seconds"], [0, 330])
            self.assertTrue(all(type(value) is int for value in loaded["service_seconds"]))
            self.assertIn("8001, Switzerland", loaded["addresses"][1])

    def test_fractional_quantity_in_actual_workbook_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=BASE) as directory:
            path = pathlib.Path(directory) / "fractional-quantity.xlsx"
            frame(Quantity=40.5).to_excel(path, index=False)
            with self.assertRaises(ValueError):
                spreadsheet.load_pickups(path)

    def test_subsecond_service_is_conservatively_rounded(self):
        self.assertEqual(domain.minutes_to_seconds("0.001"), 1)
        self.assertEqual(domain.minutes_to_seconds("0.1"), 6)
        self.assertEqual(domain.minutes_to_seconds("5.5"), 330)

    def test_example_workbook_is_ready_to_plan(self):
        loaded = spreadsheet.load_pickups(
            io.BytesIO(spreadsheet.example_workbook()), depot_address="Depot"
        )
        self.assertEqual(len(loaded["names"]), 9)
        self.assertTrue(all(name.startswith("Example Garage") for name in loaded["names"][1:]))


class OfflineGoogleMaps(FakeMaps):
    def __init__(self, addresses, **options):
        points = [(46 + i / 10, 7 + i / 10) for i in range(len(addresses))]
        matrix = [
            [0 if i == j else 600 for j in range(len(addresses))] for i in range(len(addresses))
        ]
        super().__init__(points, matrix, **options)
        self.addresses = list(addresses)
        self.geocodes = []

    def geocode(self, address, region=None):
        self.geocodes.append(address)
        lat, lng = self.locations[self.addresses.index(address)]
        return [{"geometry": {"location": {"lat": lat, "lng": lng}}}]


class WebInterfaceTests(unittest.TestCase):
    def start(self, client_factory=None, key=None):
        if client_factory is None:
            client_factory = Mock(side_effect=AssertionError("Maps must not be contacted"))
        app = server.App(client_factory=client_factory, key_loader=lambda: key)
        httpd = server.create_server(app, port=0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.port = httpd.server_address[1]

    def request(self, method, path, body=None, headers=None):
        sent = {"Host": f"127.0.0.1:{self.port}"}
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body).encode()
            sent["Content-Type"] = "application/json"
        sent.update(headers or {})
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request(method, path, body=body, headers=sent)
            response = connection.getresponse()
            return response.status, response.getheader("Content-Type", ""), response.read()
        finally:
            connection.close()

    def plan(self, workbook, settings=SETTINGS):
        body = {"workbook": base64.b64encode(workbook).decode(), "settings": settings}
        status, _, payload = self.request("POST", "/api/plan", body)
        self.assertEqual(status, 202, payload)
        job_id = json.loads(payload)["job"]
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            job = json.loads(self.request("GET", f"/api/jobs/{job_id}")[2])
            if job["state"] != "running":
                return job
            time.sleep(0.05)
        self.fail("Planning did not finish in time.")

    def test_page_assets_and_unknown_paths(self):
        self.start()
        status, content_type, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", content_type)
        self.assertIn(b"Tyre Route Optimizer", body)
        for path, kind in (
            ("/app.js", "javascript"),
            ("/app.css", "text/css"),
            ("/favicon.svg", "image/svg+xml"),
        ):
            status, content_type, _ = self.request("GET", path)
            self.assertEqual((status, kind in content_type), (200, True), path)
        self.assertEqual(self.request("GET", "/missing")[0], 404)
        self.assertEqual(self.request("GET", "/api/jobs/unknown")[0], 404)

    def test_foreign_hosts_and_non_json_posts_are_refused(self):
        self.start()
        self.assertEqual(self.request("GET", "/", headers={"Host": "attacker.example"})[0], 403)
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        self.assertEqual(self.request("POST", "/api/plan", b"workbook=x", form)[0], 415)

    def test_config_reports_capacity_defaults_and_missing_key(self):
        with patch.dict(os.environ, {}, clear=True):
            self.start(key=None)
            config = json.loads(self.request("GET", "/api/config")[2])
        self.assertEqual(config["capacity"], domain.CAPACITY)
        self.assertFalse(config["liveReady"])
        self.assertIsNone(config["mapsKey"])
        self.assertEqual(config["defaults"]["max_days"], 15)
        self.assertEqual(config["limits"]["max_days"], [1, 20])

    def test_example_workbook_download(self):
        self.start()
        status, content_type, body = self.request("GET", "/api/example.xlsx")
        self.assertEqual(status, 200)
        self.assertIn("spreadsheetml", content_type)
        loaded = spreadsheet.load_pickups(io.BytesIO(body), depot_address="Depot")
        self.assertEqual(len(loaded["names"]), 9)

    def test_live_plan_returns_checked_routes_links_and_road_shapes(self):
        workbook = workbook_bytes(Quantity=4, ServiceTime=5.5)
        fake = OfflineGoogleMaps(workbook_addresses(workbook))
        self.start(client_factory=lambda: fake, key="offline")
        job = self.plan(workbook)
        self.assertEqual(job["state"], "done", job.get("error"))
        plan = job["result"]
        route = plan["routes"][0]
        self.assertEqual(plan["totals"]["load"], 4)
        # 600 s to the garage, 330 s service, 600 s back.
        self.assertEqual(plan["totals"]["total_seconds"], 1530)
        stop = route["stops"][0]
        self.assertEqual((stop["arrival_seconds"], stop["departure_seconds"]), (600, 930))
        self.assertEqual(route["return_seconds"], 1530)
        self.assertEqual((route["distance_meters"], len(route["path"])), (2000, 3))
        self.assertTrue(route["links"][0].startswith("https://www.google.com/maps/dir/?api=1&"))
        self.assertEqual(plan["warnings"], [])
        self.assertEqual((len(fake.geocodes), len(fake.path_requests)), (2, 1))
        self.assertIn("Plan checked", plan["text"])

    def test_invalid_workbook_fails_before_contacting_maps(self):
        factory = Mock(side_effect=AssertionError("Invalid workbook must not contact Maps"))
        self.start(client_factory=factory, key="offline")
        job = self.plan(b"not an excel workbook")
        self.assertEqual(job["state"], "failed")
        self.assertIn("Excel", job["error"])
        factory.assert_not_called()

    def test_api_errors_are_shown_with_credentials_redacted(self):
        # Artificial key-like strings used only to verify redaction, never real credentials.
        error = RuntimeError(
            "test https://maps.example/?key=OFFLINE_SENTINEL&x=1 AIzaTEST_FAKE_SECRET"
        )
        self.start(client_factory=Mock(side_effect=error), key="offline")
        job = self.plan(workbook_bytes(Quantity=4, ServiceTime=5))
        self.assertEqual(job["state"], "failed")
        self.assertIn("[redacted]", job["error"])
        self.assertNotIn("OFFLINE_SENTINEL", job["error"])
        self.assertNotIn("AIzaTEST_FAKE_SECRET", job["error"])

    def test_missing_road_shapes_only_add_a_warning(self):
        workbook = workbook_bytes(Quantity=4, ServiceTime=5)
        fake = OfflineGoogleMaps(workbook_addresses(workbook), path_error="Routes API blocked")
        self.start(client_factory=lambda: fake, key="offline")
        job = self.plan(workbook)
        self.assertEqual(job["state"], "done", job.get("error"))
        plan = job["result"]
        self.assertIsNone(plan["routes"][0]["path"])
        self.assertIsNone(plan["totals"]["distance_meters"])
        self.assertIn("Routes API blocked", plan["warnings"][0])

    def test_invalid_settings_and_uploads_are_rejected_before_planning(self):
        self.start(key="offline")
        workbook = base64.b64encode(b"x").decode()
        body = {"workbook": workbook, "settings": dict(SETTINGS, max_days=0)}
        status, _, payload = self.request("POST", "/api/plan", body)
        self.assertEqual(status, 400)
        self.assertIn("Maximum number of days", json.loads(payload)["error"])
        status, _, payload = self.request(
            "POST", "/api/plan", {"workbook": "%%%", "settings": SETTINGS}
        )
        self.assertEqual(status, 400)
        self.assertIn("damaged", json.loads(payload)["error"])

    def test_offline_demo_has_a_schedule_without_map_positions(self):
        self.start()
        status, _, payload = self.request("POST", "/api/demo", {})
        self.assertEqual(status, 200)
        plan = json.loads(payload)
        self.assertTrue(plan["synthetic"])
        self.assertEqual(plan["totals"]["load"], 138)
        self.assertIsNone(plan["depot"]["position"])
        for route in plan["routes"]:
            self.assertEqual(route["return_seconds"], route["total_seconds"])
            self.assertEqual(route["links"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
