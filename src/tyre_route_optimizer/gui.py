"""Qt desktop interface; imported only when a graphical session is requested."""

import os
import sys

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .domain import CAPACITY
from .maps import _safe_error, create_maps_client, fetch_time_matrix, get_location
from .presentation import format_solution
from .solver import build_solution
from .spreadsheet import DEPOT_NAME, load_pickups


class PlanningWorker(QThread):
    progress = pyqtSignal(str)
    completed = pyqtSignal(object, object)
    failed = pyqtSignal(str)

    def __init__(self, path, days, limit, search, buffer, depot_name, depot_address):
        super().__init__()
        self.settings = path, days, limit, search, buffer, depot_name, depot_address

    def run(self):
        try:
            path, days, limit, search, buffer, depot_name, depot_address = self.settings
            self.progress.emit("Reading and validating the spreadsheet…")
            data = load_pickups(path, depot_name=depot_name, depot_address=depot_address)
            if not depot_address.strip():
                raise ValueError("Enter a depot address before planning live routes.")
            if sum(data["quantities"]) > days * CAPACITY:
                raise ValueError(
                    "The total tyre quantity exceeds capacity across the selected days."
                )
            client = create_maps_client()
            locations = []
            for index, address in enumerate(data["addresses"]):
                self.progress.emit(f"Locating address {index + 1} of {len(data['addresses'])}…")
                locations.append(get_location(address, client))
            self.progress.emit("Retrieving driving times…")
            data["travel_seconds"] = fetch_time_matrix(locations, client)
            data["locations"] = locations
            self.progress.emit("Finding routes…")
            result = build_solution(data, days, limit, search, buffer)
            self.completed.emit(data, result)
        except Exception as error:
            self.failed.emit(_safe_error(error))


class CVRPSolver(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Tyre Route Optimizer")
        self.resize(1000, 650)
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.addWidget(QLabel(f"Capacity: {CAPACITY} tyres · one route per day"))
        depot_layout = QHBoxLayout()
        depot_layout.addWidget(QLabel("Depot name:"))
        self.depot_name_edit = QLineEdit(os.environ.get("TYRE_DEPOT_NAME", DEPOT_NAME))
        depot_layout.addWidget(self.depot_name_edit)
        depot_layout.addWidget(QLabel("Depot address:"))
        self.depot_address_edit = QLineEdit(os.environ.get("TYRE_DEPOT_ADDRESS", ""))
        self.depot_address_edit.setPlaceholderText("Enter your own depot street, postcode and town")
        depot_layout.addWidget(self.depot_address_edit, 2)
        layout.addLayout(depot_layout)
        file_layout = QHBoxLayout()
        self.file_label = QLabel("No file selected")
        self.file_button = QPushButton("Upload Excel File")
        self.file_button.clicked.connect(self.upload_file)
        file_layout.addWidget(self.file_label, 1)
        file_layout.addWidget(self.file_button)
        layout.addLayout(file_layout)
        parameters = QHBoxLayout()
        for attribute, label, minimum, maximum, default in (
            ("days_spinbox", "Max days:", 1, 20, 15),
            ("solve_time_spinbox", "Search time (seconds):", 1, 600, 5),
            ("max_minutes_spinbox", "Max total minutes per day:", 1, 800, 500),
            ("puffer_time_spinbox", "Buffer per pickup (minutes):", 0, 60, 15),
        ):
            parameters.addWidget(QLabel(label))
            box = QSpinBox()
            box.setRange(minimum, maximum)
            box.setValue(default)
            setattr(self, attribute, box)
            parameters.addWidget(box)
        layout.addLayout(parameters)
        self.optimize_button = QPushButton("Start Optimization")
        self.optimize_button.clicked.connect(self.start_optimization)
        layout.addWidget(self.optimize_button)
        self.results_text = QTextEdit()
        self.results_text.setReadOnly(True)
        layout.addWidget(self.results_text, 1)
        self.uploaded_file = None
        self.worker = None

    def upload_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open Excel File", "", "Excel Files (*.xlsx)")
        if path:
            self.uploaded_file = path
            self.file_label.setText(path)

    def start_optimization(self):
        if not self.uploaded_file:
            self.results_text.setPlainText("Please upload an Excel file first.")
            return
        if self.worker is not None:
            return
        self.results_text.clear()
        self.worker = PlanningWorker(
            self.uploaded_file,
            self.days_spinbox.value(),
            self.max_minutes_spinbox.value() * 60,
            self.solve_time_spinbox.value(),
            self.puffer_time_spinbox.value() * 60,
            self.depot_name_edit.text().strip() or DEPOT_NAME,
            self.depot_address_edit.text().strip(),
        )
        self.file_button.setEnabled(False)
        self.optimize_button.setEnabled(False)
        self.depot_name_edit.setEnabled(False)
        self.depot_address_edit.setEnabled(False)
        self.worker.progress.connect(self.show_progress)
        self.worker.completed.connect(self.show_solution)
        self.worker.failed.connect(self.show_error)
        self.worker.finished.connect(self.worker_finished)
        self.worker.start()

    def show_progress(self, message):
        self.results_text.setPlainText(message)

    def show_solution(self, data, result):
        self.results_text.setPlainText(format_solution(data, result))

    def show_error(self, message):
        self.results_text.setPlainText("Could not create a plan.\n\n" + message)

    def worker_finished(self):
        worker = self.worker
        self.worker = None
        self.file_button.setEnabled(True)
        self.optimize_button.setEnabled(True)
        self.depot_name_edit.setEnabled(True)
        self.depot_address_edit.setEnabled(True)
        if worker:
            worker.deleteLater()

    def closeEvent(self, event):
        if self.worker is not None and self.worker.isRunning():
            self.results_text.setPlainText(
                "Planning is still running. Please wait for it to finish before closing."
            )
            event.ignore()
        else:
            event.accept()


def run_gui():
    application = QApplication(sys.argv)
    window = CVRPSolver()
    window.show()
    return application.exec()
