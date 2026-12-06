"""Offline solver regression tests; Google Maps calls are mocked."""

import copy
import pathlib
import unittest

import pandas as pd

from tyre_route_optimizer import domain, maps, spreadsheet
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
    def __init__(
        self, locations, matrix, top_status="OK", element_status="OK", missing_duration=False
    ):
        self.locations = locations
        self.matrix = matrix
        self.top_status = top_status
        self.element_status = element_status
        self.missing_duration = missing_duration
        self.requests = []

    def index(self, location):
        if isinstance(location, str):
            location = tuple(float(value) for value in location.split(","))
        return self.locations.index(tuple(location))

    def distance_matrix(self, origins, destinations, mode=None, **kwargs):
        self.requests.append((list(origins), list(destinations)))
        rows = []
        for origin in origins:
            values = []
            for destination in destinations:
                element = {"status": self.element_status}
                if not self.missing_duration:
                    element["duration"] = {
                        "value": self.matrix[self.index(origin)][self.index(destination)]
                    }
                values.append(element)
            rows.append({"elements": values})
        return {"status": self.top_status, "rows": rows}


class MatrixTests(unittest.TestCase):
    def test_seconds_preserved_and_batching_complete(self):
        locations = [(46 + i / 10, 7 + i / 10) for i in range(4)]
        expected = [[0 if i == j else 3629 + i + j for j in range(4)] for i in range(4)]
        fake = FakeMaps(locations, expected)
        actual = maps.fetch_time_matrix(locations, fake, max_batch_size=2)
        self.assertEqual(actual, expected)
        self.assertTrue(all(len(destinations) <= 2 for _, destinations in fake.requests))
        self.assertTrue(all(isinstance(v, int) for row in actual for v in row))

    def test_unroutable_and_missing_duration_have_clear_errors(self):
        points = [(46, 7), (46.1, 7.1)]
        variants = [
            dict(element_status="ZERO_RESULTS", missing_duration=True),
            dict(missing_duration=True),
            dict(top_status="REQUEST_DENIED"),
        ]
        for variant in variants:
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                maps.fetch_time_matrix(points, FakeMaps(points, [[0, 600], [600, 0]], **variant))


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
