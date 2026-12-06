"""Offline solver regression tests; Google Maps calls are mocked."""

import copy
import io
import json
import pathlib
import unittest
import urllib.error
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pandas as pd

from tyre_route_optimizer import domain, maps, presentation, spreadsheet
from tyre_route_optimizer import solver as routing

BASE = pathlib.Path(__file__).resolve().parent
HEADERS = ["Recipient_Name", "Address_Line1", "Postal_Code", "ServiceTime", "Quantity"]


def frame(**changes):
    values = {
        "Recipient_Name": "Test Garage",
        "Address_Line1": "Test Street 1",
        "Postal_Code": "8001",
        "ServiceTime": 5,
        "Quantity": 40,
    }
    values.update(changes)
    return pd.DataFrame([values], columns=HEADERS)


def data(matrix=None, quantities=None, service=None):
    matrix = matrix if matrix is not None else [[0, 600, 900], [600, 0, 480], [900, 480, 0]]
    n = len(matrix)
    return {
        "names": ["Depot"] + [f"Test Garage {i}" for i in range(1, n)],
        "addresses": [f"Test address {i}" for i in range(n)],
        "service_seconds": list(service if service is not None else [0] + [300] * (n - 1)),
        "quantities": list(quantities if quantities is not None else [0] + [40] * (n - 1)),
        "travel_seconds": copy.deepcopy(matrix),
    }


def solve(d, days=1, limit=3600, buffer=0):
    return routing.build_solution(
        d, max_days=days, max_seconds=limit, solve_seconds=1, buffer_seconds=buffer
    )


def route_dict(d, nodes, buffer=0):
    travel = sum(d["travel_seconds"][a][b] for a, b in zip(nodes, nodes[1:]))
    services = sum(d["service_seconds"][node] + buffer for node in nodes[1:-1])
    return {
        "nodes": nodes,
        "load": sum(d["quantities"][node] for node in nodes[1:-1]),
        "travel_seconds": travel,
        "service_seconds": services,
        "total_seconds": travel + services,
    }


def assert_independent_solution(test, d, result, limit, buffer=0):
    routes = result["routes"]
    visited = []
    expected_totals = {
        "total_load": 0,
        "total_travel_seconds": 0,
        "total_service_seconds": 0,
        "total_seconds": 0,
    }
    for route in routes:
        nodes = route["nodes"]
        test.assertEqual(nodes[0], 0)
        test.assertEqual(nodes[-1], 0)
        test.assertNotIn(0, nodes[1:-1])
        visited.extend(nodes[1:-1])
        expected = route_dict(d, nodes, buffer)
        for key in ("load", "travel_seconds", "service_seconds", "total_seconds"):
            test.assertEqual(route[key], expected[key], f"Wrong {key}: {route}")
            test.assertIsInstance(route[key], int)
        test.assertLessEqual(route["load"], 95)
        test.assertLessEqual(route["total_seconds"], limit)
        expected_totals["total_load"] += expected["load"]
        expected_totals["total_travel_seconds"] += expected["travel_seconds"]
        expected_totals["total_service_seconds"] += expected["service_seconds"]
        expected_totals["total_seconds"] += expected["total_seconds"]
    test.assertEqual(sorted(visited), list(range(1, len(d["names"]))))
    for key, expected in expected_totals.items():
        test.assertEqual(result[key], expected, key)
    domain.validate_routes(d, routes, max_seconds=limit, buffer_seconds=buffer)


class InputValidationTests(unittest.TestCase):
    def test_valid_numeric_strings_and_fractional_service_minutes(self):
        normalized = spreadsheet.validate_input_frame(frame(Quantity="4", ServiceTime="5.5"))
        self.assertEqual(normalized["Quantity"].tolist(), [4])
        self.assertEqual(normalized["ServiceTime"].tolist(), [5.5])

    def test_fractional_or_invalid_quantity_rejected(self):
        for quantity in [100.5, 0.5, 0, -1, float("inf"), float("nan"), "", "abc", None]:
            with self.subTest(quantity=repr(quantity)), self.assertRaises(ValueError):
                spreadsheet.validate_input_frame(frame(Quantity=quantity))

    def test_invalid_service_rejected(self):
        for service in [-1, float("inf"), float("nan"), "", "abc", None]:
            with self.subTest(service=repr(service)), self.assertRaises(ValueError):
                spreadsheet.validate_input_frame(frame(ServiceTime=service))

    def test_empty_missing_headers_and_blank_address_rejected(self):
        invalid = [
            pd.DataFrame(columns=HEADERS),
            frame().drop(columns=["Quantity"]),
            frame(Address_Line1="   "),
            frame(Postal_Code=None),
        ]
        for candidate in invalid:
            with (
                self.subTest(columns=list(candidate.columns), rows=len(candidate)),
                self.assertRaises(ValueError),
            ):
                spreadsheet.validate_input_frame(candidate)


class FakeMaps:
    """Answers like the Routes API: zero indices omitted, elements in no fixed order."""

    def __init__(
        self,
        locations,
        matrix,
        condition="ROUTE_EXISTS",
        element_error=None,
        missing_duration=False,
        drop_last=False,
        path_error=None,
    ):
        self.locations = locations
        self.matrix = matrix
        self.condition = condition
        self.element_error = element_error
        self.missing_duration = missing_duration
        self.drop_last = drop_last
        self.path_error = path_error
        self.requests = []
        self.path_requests = []

    def index(self, location):
        if isinstance(location, str):
            location = tuple(float(value) for value in location.split(","))
        return self.locations.index(tuple(location))

    def compute_route_path(self, points):
        self.path_requests.append(list(points))
        if self.path_error:
            raise ValueError(self.path_error)
        path = [self.locations[self.index(point)] for point in points]
        return {"path": path, "distance_meters": 1000 * (len(points) - 1)}

    def compute_route_matrix(self, origins, destinations):
        self.requests.append((list(origins), list(destinations)))
        elements = []
        for i, origin in enumerate(origins):
            for j, destination in enumerate(destinations):
                element = {"condition": self.condition, "status": self.element_error or {}}
                if i:
                    element["originIndex"] = i
                if j:
                    element["destinationIndex"] = j
                if not self.missing_duration:
                    seconds = self.matrix[self.index(origin)][self.index(destination)]
                    element["duration"] = f"{seconds}s"
                elements.append(element)
        elements.reverse()
        if self.drop_last:
            elements.pop()
        return elements


class MatrixTests(unittest.TestCase):
    def test_seconds_preserved_and_batching_complete(self):
        locations = [(46 + i / 10, 7 + i / 10) for i in range(5)]
        expected = [[0 if i == j else 3629 + 7 * i + j for j in range(5)] for i in range(5)]
        fake = FakeMaps(locations, expected)
        actual = maps.fetch_time_matrix(locations, fake, max_batch_size=2)
        self.assertEqual(actual, expected)
        self.assertTrue(all(len(o) <= 2 and len(d) <= 2 for o, d in fake.requests))
        self.assertEqual(sum(len(o) * len(d) for o, d in fake.requests), 25)
        self.assertTrue(all(type(v) is int for row in actual for v in row))

    def test_unroutable_missing_and_incomplete_elements_have_clear_errors(self):
        points = [(46, 7), (46.1, 7.1)]
        variants = [
            dict(condition="ROUTE_NOT_FOUND", missing_duration=True),
            dict(missing_duration=True),
            dict(element_error={"code": 5, "message": "Location not routable"}),
            dict(drop_last=True),
        ]
        for variant in variants:
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                maps.fetch_time_matrix(points, FakeMaps(points, [[0, 600], [600, 0]], **variant))

    def test_batch_size_is_limited_to_routes_api_maximum(self):
        points = [(46, 7), (46.1, 7.1)]
        with self.assertRaises(ValueError):
            maps.fetch_time_matrix(points, FakeMaps(points, [[0, 1], [1, 0]]), max_batch_size=26)

    def test_duration_strings_are_whole_seconds_rounded_up(self):
        self.assertEqual(maps._duration_seconds("754s"), 754)
        self.assertEqual(maps._duration_seconds("0s"), 0)
        self.assertEqual(maps._duration_seconds("12.2s"), 13)
        for bad in (None, "", "12", "-3s", "abc", 12):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                maps._duration_seconds(bad)


class RoutesClientTests(unittest.TestCase):
    # Artificial key-like string used only offline, never a real credential.
    KEY = "AIzaOFFLINE_TEST_ONLY"

    def test_request_sends_coordinates_key_header_and_field_mask(self):
        calls = []

        def fake_urlopen(request, timeout):
            calls.append(request)
            return io.BytesIO(b'[{"condition": "ROUTE_EXISTS", "status": {}, "duration": "9s"}]')

        with patch("urllib.request.urlopen", fake_urlopen):
            elements = maps.MapsClient(self.KEY).compute_route_matrix(
                ["47.37,8.54"], [(47.38, 8.55)]
            )
        self.assertEqual(elements[0]["duration"], "9s")
        request = calls[0]
        self.assertEqual(request.full_url, maps.ROUTE_MATRIX_URL)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("X-goog-api-key"), self.KEY)
        self.assertEqual(request.get_header("X-goog-fieldmask"), maps.ROUTE_MATRIX_FIELDS)
        self.assertNotIn(self.KEY, request.full_url)
        body = json.loads(request.data)
        self.assertEqual(body["travelMode"], "DRIVE")
        self.assertEqual(
            body["origins"][0]["waypoint"]["location"]["latLng"],
            {"latitude": 47.37, "longitude": 8.54},
        )
        self.assertEqual(
            body["destinations"][0]["waypoint"]["location"]["latLng"],
            {"latitude": 47.38, "longitude": 8.55},
        )

    def test_http_errors_name_the_reason(self):
        payload = json.dumps(
            [
                {
                    "error": {
                        "code": 403,
                        "message": "Routes API has not been used in project 1 before.",
                        "status": "PERMISSION_DENIED",
                        "details": [{"reason": "SERVICE_DISABLED"}],
                    }
                }
            ]
        ).encode()
        for body, expected in ((payload, "SERVICE_DISABLED"), (b"not json", "HTTP 403")):
            error = urllib.error.HTTPError(
                maps.ROUTE_MATRIX_URL, 403, "Forbidden", {}, io.BytesIO(body)
            )
            with (
                self.subTest(expected=expected),
                patch("urllib.request.urlopen", side_effect=error),
                self.assertRaises(ValueError) as caught,
            ):
                maps.MapsClient(self.KEY).compute_route_matrix(["47,8"], ["47.1,8.1"])
            self.assertIn(expected, str(caught.exception))
            self.assertIn("Routes API is enabled", str(caught.exception))

    def test_polyline_decoding_matches_googles_documented_example(self):
        self.assertEqual(
            maps.decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@"),
            [(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)],
        )
        for bad in ("_p~iF", None, "\x7f\x7f"):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                maps.decode_polyline(bad)

    def test_route_path_keeps_stop_order_and_splits_long_routes(self):
        bodies = []
        # Google's documented example line: three points per request.
        line = "_p~iF~ps|U_ulLnnqC_mqNvxq`@"

        def fake_urlopen(request, timeout):
            self.assertEqual(request.full_url, maps.ROUTES_URL)
            self.assertEqual(request.get_header("X-goog-fieldmask"), maps.ROUTE_FIELDS)
            bodies.append(json.loads(request.data))
            payload = {"routes": [{"distanceMeters": 1500, "polyline": {"encodedPolyline": line}}]}
            return io.BytesIO(json.dumps(payload).encode())

        def latitude(waypoint):
            return waypoint["location"]["latLng"]["latitude"]

        points = [f"47.{index:02d},8.5" for index in range(30)]
        with patch("urllib.request.urlopen", fake_urlopen):
            shape = maps.MapsClient(self.KEY).compute_route_path(points)
        first, second = bodies
        self.assertEqual(len(first["intermediates"]), maps.MAX_INTERMEDIATES)
        self.assertEqual((latitude(first["origin"]), latitude(first["destination"])), (47.0, 47.26))
        self.assertEqual(latitude(second["origin"]), 47.26)
        self.assertEqual([latitude(point) for point in second["intermediates"]], [47.27, 47.28])
        self.assertEqual(latitude(second["destination"]), 47.29)
        self.assertEqual(first["travelMode"], "DRIVE")
        self.assertEqual(shape["distance_meters"], 3000)
        self.assertEqual(len(shape["path"]), 5)  # Segments share their joining point.

    def test_route_path_without_routes_is_an_error(self):
        with (
            patch("urllib.request.urlopen", lambda request, timeout: io.BytesIO(b"{}")),
            self.assertRaises(ValueError),
        ):
            maps.MapsClient(self.KEY).compute_route_path(["47,8", "47.1,8.1"])


class PresentationTests(unittest.TestCase):
    def test_google_maps_links_split_after_nine_waypoints(self):
        points = [f"47.{index:02d},8.5" for index in range(13)]
        links = presentation.google_maps_links(points)
        self.assertEqual(len(links), 2)
        self.assertTrue(links[0].startswith("https://www.google.com/maps/dir/?api=1&"))
        first, second = (parse_qs(urlsplit(link).query) for link in links)
        self.assertEqual(first["travelmode"], ["driving"])
        self.assertEqual((first["origin"], first["destination"]), (["47.00,8.5"], ["47.10,8.5"]))
        self.assertEqual(first["waypoints"][0].split("|"), points[1:10])
        self.assertEqual((second["origin"], second["destination"]), (["47.10,8.5"], ["47.12,8.5"]))
        self.assertEqual(second["waypoints"], ["47.11,8.5"])
        self.assertNotIn("waypoints", presentation.google_maps_links(points[:2])[0])

    def test_schedule_and_view_match_the_checked_route_totals(self):
        d = data()
        d["locations"] = ["47.0,8.0", "47.1,8.1", "47.2,8.2"]
        result = solve(d, buffer=120)
        shape = {"path": [(47.0, 8.0), (47.2, 8.2)], "distance_meters": 4200}
        view = presentation.plan_view(d, result, 120, shapes={0: shape})
        route, nodes = view["routes"][0], result["routes"][0]["nodes"]
        self.assertEqual([stop["node"] for stop in route["stops"]], nodes[1:-1])
        first = route["stops"][0]
        self.assertEqual(first["arrival_seconds"], d["travel_seconds"][0][nodes[1]])
        self.assertEqual(first["departure_seconds"], first["arrival_seconds"] + 300 + 120)
        self.assertEqual(route["return_seconds"], route["total_seconds"])
        self.assertEqual(
            (route["distance_meters"], view["totals"]["distance_meters"]), (4200, 4200)
        )
        self.assertEqual(view["depot"]["position"], {"lat": 47.0, "lng": 8.0})
        self.assertEqual(len(route["links"]), 1)
        self.assertIn("Google Maps: https://www.google.com/maps/dir/?api=1", view["text"])
        without_shapes = presentation.plan_view(d, result, 120)
        self.assertIsNone(without_shapes["routes"][0]["path"])
        self.assertIsNone(without_shapes["totals"]["distance_meters"])


class SolverTests(unittest.TestCase):
    def test_valid_route_counts_returns_and_totals(self):
        d = data()
        result = solve(d, buffer=120)
        assert_independent_solution(self, d, result, limit=3600, buffer=120)
        self.assertEqual(result["total_load"], 80)
        self.assertEqual(result["total_travel_seconds"], 1980)
        self.assertEqual(result["total_service_seconds"], 840)
        self.assertEqual(result["total_seconds"], 2820)

    def test_decimal_service_converted_to_seconds_enforces_time(self):
        d = data(matrix=[[0, 600], [600, 0]], quantities=[0, 1], service=[0, 330])
        with self.assertRaises(ValueError):
            solve(d, limit=1200)
        result = solve(d, limit=1530)
        assert_independent_solution(self, d, result, limit=1530)
        self.assertEqual(result["total_seconds"], 1530)

    def test_per_leg_rounding_overrun_rejected(self):
        d = data(matrix=[[0, 3629], [3629, 0]], quantities=[0, 1], service=[0, 0])
        with self.assertRaises(ValueError):
            solve(d, limit=7200)
        result = solve(d, limit=7258)
        assert_independent_solution(self, d, result, limit=7258)
        self.assertEqual(result["total_seconds"], 7258)

    def test_capacity_greater_than_95_rejected(self):
        d = data(matrix=[[0, 600], [600, 0]], quantities=[0, 96], service=[0, 0])
        with self.assertRaises(ValueError):
            solve(d, days=3)

    def test_valid_capacity_split_across_days(self):
        d = data(quantities=[0, 60, 60])
        result = solve(d, days=2)
        assert_independent_solution(self, d, result, limit=3600)
        self.assertEqual(len([r for r in result["routes"] if len(r["nodes"]) > 2]), 2)

    def test_fractional_quantity_at_solver_boundary_rejected(self):
        d = data(matrix=[[0, 600], [600, 0]], quantities=[0, 100.5], service=[0, 0])
        with self.assertRaises(ValueError):
            solve(d)

    def test_empty_solver_data_rejected(self):
        d = data(matrix=[[0]], quantities=[0], service=[0])
        with self.assertRaises(ValueError):
            solve(d)


class IndependentValidationTests(unittest.TestCase):
    def test_valid_route_is_accepted(self):
        d = data()
        domain.validate_routes(d, [route_dict(d, [0, 1, 2, 0])], max_seconds=3600, buffer_seconds=0)

    def test_duplicate_or_missing_stop_rejected(self):
        d = data()
        for nodes in [[0, 1, 1, 2, 0], [0, 1, 0], [0, 0]]:
            with self.subTest(nodes=nodes), self.assertRaises(ValueError):
                domain.validate_routes(
                    d, [route_dict(d, nodes)], max_seconds=10000, buffer_seconds=0
                )

    def test_overload_and_actual_time_overrun_rejected(self):
        overloaded = data(quantities=[0, 60, 60])
        with self.assertRaises(ValueError):
            domain.validate_routes(
                overloaded,
                [route_dict(overloaded, [0, 1, 2, 0])],
                max_seconds=3600,
                buffer_seconds=0,
            )
        long_trip = data(matrix=[[0, 3629], [3629, 0]], quantities=[0, 1], service=[0, 0])
        with self.assertRaises(ValueError):
            domain.validate_routes(
                long_trip, [route_dict(long_trip, [0, 1, 0])], max_seconds=7200, buffer_seconds=0
            )

    def test_intermediate_depot_return_rejected(self):
        d = data()
        route = route_dict(d, [0, 1, 0, 2, 0])
        with self.assertRaises(ValueError):
            domain.validate_routes(d, [route], max_seconds=10000, buffer_seconds=0)

    def test_bad_endpoints_and_noncustomer_indices_rejected(self):
        d = data()
        cases = [{"nodes": [1, 2, 0]}, {"nodes": [0, 1, 2]}, {"nodes": [0, 1, 99, 0]}]
        for route in cases:
            with self.subTest(route=route), self.assertRaises(ValueError):
                domain.validate_routes(d, [route], max_seconds=3600, buffer_seconds=0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
