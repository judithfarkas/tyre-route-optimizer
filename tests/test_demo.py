"""Offline demonstration and import-boundary checks."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tyre_route_optimizer.cli import main
from tyre_route_optimizer.demo import load_demo, run_demo
from tyre_route_optimizer.domain import validate_routes


class DemoTests(unittest.TestCase):
    def test_demo_is_repeatable_and_independently_feasible(self):
        first, second = run_demo(), run_demo()
        self.assertEqual(first, second)
        self.assertTrue(first["synthetic"])
        self.assertEqual(first["total_load"], 138)
        self.assertEqual(len(first["routes"]), 2)
        fixture = load_demo()
        validate_routes(
            fixture["data"],
            first["routes"],
            fixture["settings"]["max_seconds"],
            fixture["settings"]["buffer_seconds"],
        )

    def test_cli_writes_route_json_without_credentials(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            path = Path(directory) / "result.json"
            self.assertEqual(main(["--demo", "--output", str(path)]), 0)
            result = json.loads(path.read_text())
            self.assertTrue(result["synthetic"])
            self.assertEqual(result["total_load"], 138)
            self.assertTrue(
                all(location["name"].startswith("Demo ") for location in result["locations"])
            )

    def test_domain_and_demo_imports_do_not_load_server_or_maps_clients(self):
        process = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; import tyre_route_optimizer.domain, tyre_route_optimizer.demo; "
                "assert 'tyre_route_optimizer.server' not in sys.modules; "
                "assert 'googlemaps' not in sys.modules",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(process.returncode, 0, process.stderr)

    def test_cli_rejects_an_invalid_port(self):
        with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            main(["--port", "70000"])


if __name__ == "__main__":
    unittest.main()
