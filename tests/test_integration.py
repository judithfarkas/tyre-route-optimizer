"""Actual XLSX parsing and Qt worker retry tests; all Maps calls mocked offline."""

import os
import pathlib
import tempfile
import time
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication
from test_routing import BASE, FakeMaps, frame

from tyre_route_optimizer import domain, gui, spreadsheet

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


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


class OfflineGoogleMaps(FakeMaps):
    def __init__(self, addresses):
        points = [(46 + i / 10, 7 + i / 10) for i in range(len(addresses))]
        matrix = [
            [0 if i == j else 600 for j in range(len(addresses))] for i in range(len(addresses))
        ]
        super().__init__(points, matrix)
        self.addresses = list(addresses)
        self.geocodes = []

    def geocode(self, address, region=None):
        self.geocodes.append(address)
        index = self.addresses.index(address)
        lat, lng = self.locations[index]
        return [{"geometry": {"location": {"lat": lat, "lng": lng}}}]


def finish_worker(window, application, timeout=8):
    deadline = time.monotonic() + timeout
    while window.worker is not None and time.monotonic() < deadline:
        application.processEvents()
        time.sleep(0.01)
    application.processEvents()
    if window.worker is not None:
        # Avoid destroying a running QThread if a test fails.
        window.worker.wait(5000)
        application.processEvents()
        raise AssertionError("Qt planning worker failed to finish and release UI within timeout")


class QtWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def test_invalid_workbook_shows_error_and_retry_succeeds(self):
        window = gui.CVRPSolver()
        window.depot_address_edit.setText("Synthetic depot for offline tests")
        window.days_spinbox.setValue(1)
        window.solve_time_spinbox.setValue(1)
        window.max_minutes_spinbox.setValue(60)
        window.puffer_time_spinbox.setValue(0)
        try:
            window.uploaded_file = str(BASE / "does-not-exist-for-offline-test.xlsx")
            with patch.object(
                gui,
                "create_maps_client",
                side_effect=AssertionError("Invalid workbook must not contact Maps"),
            ) as client:
                window.start_optimization()
                self.assertFalse(window.optimize_button.isEnabled())
                self.assertFalse(window.file_button.isEnabled())
                finish_worker(window, self.application)
                client.assert_not_called()
            self.assertIn("Could not create a plan", window.results_text.toPlainText())
            self.assertIn("Excel", window.results_text.toPlainText())
            self.assertTrue(window.optimize_button.isEnabled())
            self.assertTrue(window.file_button.isEnabled())
            with tempfile.TemporaryDirectory(dir=BASE) as directory:
                path = pathlib.Path(directory) / "valid-retry.xlsx"
                frame(Quantity=4, ServiceTime=5.5).to_excel(path, index=False)
                loaded = spreadsheet.load_pickups(
                    path,
                    depot_name=window.depot_name_edit.text(),
                    depot_address=window.depot_address_edit.text(),
                )
                fake = OfflineGoogleMaps(loaded["addresses"])
                window.uploaded_file = str(path)
                with patch.object(gui, "create_maps_client", return_value=fake):
                    window.start_optimization()
                    finish_worker(window, self.application)
                output = window.results_text.toPlainText()
                self.assertIn("Plan checked", output)
                self.assertIn("Total tyres: 4", output)
                self.assertIn("0h 25m 30s", output)
                self.assertEqual(len(fake.geocodes), 2)
                self.assertTrue(window.optimize_button.isEnabled())
                self.assertTrue(window.file_button.isEnabled())
        finally:
            if window.worker is not None:
                window.worker.wait(10000)
                self.application.processEvents()
            window.close()
            window.deleteLater()
            self.application.processEvents()

    def test_api_error_is_visible_and_key_redacted(self):
        window = gui.CVRPSolver()
        window.depot_address_edit.setText("Synthetic depot for offline tests")
        try:
            with tempfile.TemporaryDirectory(dir=BASE) as directory:
                path = pathlib.Path(directory) / "api-error.xlsx"
                frame(Quantity=4, ServiceTime=5).to_excel(path, index=False)
                window.uploaded_file = str(path)
                # Artificial key-like string used only to verify redaction, never a real credential.
                artificial_error = RuntimeError(
                    "test https://maps.example/?key=OFFLINE_SENTINEL&x=1 AIzaTEST_FAKE_SECRET"
                )
                with patch.object(gui, "create_maps_client", side_effect=artificial_error):
                    window.start_optimization()
                    finish_worker(window, self.application)
                output = window.results_text.toPlainText()
                self.assertIn("Could not create a plan", output)
                self.assertIn("[redacted]", output)
                self.assertNotIn("OFFLINE_SENTINEL", output)
                self.assertNotIn("AIzaTEST_FAKE_SECRET", output)
                self.assertTrue(window.optimize_button.isEnabled())
                self.assertTrue(window.file_button.isEnabled())
        finally:
            if window.worker is not None:
                window.worker.wait(10000)
                self.application.processEvents()
            window.close()
            window.deleteLater()
            self.application.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)
