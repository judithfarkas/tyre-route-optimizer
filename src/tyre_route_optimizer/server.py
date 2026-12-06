"""Local web interface: the planner page and a small JSON API, served on 127.0.0.1 only."""

import base64
import binascii
import io
import json
import os
import threading
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import urlsplit

from .domain import CAPACITY
from .maps import _safe_error, create_maps_client, load_api_key
from .planning import DEFAULTS, LIMITS, demo_plan, normalize_settings, plan_live
from .spreadsheet import example_workbook

DEFAULT_PORT = 8765
MAX_BODY_BYTES = 16 * 1024 * 1024
MAX_FINISHED_JOBS = 20
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}


def _configured_key():
    try:
        return load_api_key()
    except ValueError:
        return None


class Jobs:
    """Plans run in background threads while the page polls for progress."""

    def __init__(self):
        self._lock = threading.Lock()
        self._jobs = {}

    def start(self, work):
        job_id = uuid.uuid4().hex
        job = {"state": "running", "progress": "Starting…", "result": None, "error": None}
        with self._lock:
            self._forget_finished()
            self._jobs[job_id] = job

        def progress(message):
            with self._lock:
                job["progress"] = message

        def run():
            try:
                outcome = {"state": "done", "result": work(progress)}
            except Exception as error:  # Shown in the page; credentials are redacted.
                outcome = {"state": "failed", "error": _safe_error(error)}
            with self._lock:
                job.update(outcome)

        threading.Thread(target=run, name=f"plan-{job_id[:8]}", daemon=True).start()
        return job_id

    def get(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None

    def _forget_finished(self):
        finished = [key for key, job in self._jobs.items() if job["state"] != "running"]
        for key in finished[: max(0, len(finished) - MAX_FINISHED_JOBS)]:
            del self._jobs[key]


class App:
    """What the request handler needs; tests pass offline Maps clients and keys."""

    def __init__(self, client_factory=create_maps_client, key_loader=_configured_key):
        self.client_factory = client_factory
        self.key_loader = key_loader
        self.jobs = Jobs()

    def config(self):
        key = self.key_loader()
        return {
            "capacity": CAPACITY,
            "defaults": DEFAULTS,
            "limits": {name: [low, high] for name, (low, high, _) in LIMITS.items()},
            "liveReady": key is not None,
            # The interactive map runs in the browser and needs the Maps JavaScript API.
            "mapsKey": os.environ.get("GOOGLE_MAPS_BROWSER_KEY", "").strip() or key,
            "mapId": os.environ.get("GOOGLE_MAPS_MAP_ID", "").strip() or "DEMO_MAP_ID",
        }

    def start_plan(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("Send the workbook and settings as a JSON object.")
        settings = normalize_settings(payload.get("settings"))
        workbook = _decode_workbook(payload.get("workbook"))
        return self.jobs.start(
            lambda progress: plan_live(
                io.BytesIO(workbook),
                settings,
                client_factory=self.client_factory,
                progress=progress,
            )
        )


def _decode_workbook(value):
    if not isinstance(value, str) or not value:
        raise ValueError("Choose an Excel workbook with your pickups first.")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("The workbook upload is damaged. Please choose the file again.") from None


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "TyreRouteOptimizer"

        def log_message(self, format, *args):
            pass  # Keep the terminal readable; errors are shown in the page.

        def do_GET(self):
            if not self._host_allowed():
                return self._json(HTTPStatus.FORBIDDEN, {"error": "Unknown host."})
            path = urlsplit(self.path).path
            if path in STATIC_FILES:
                name, content_type = STATIC_FILES[path]
                body = files("tyre_route_optimizer").joinpath("web", name).read_bytes()
                return self._send(HTTPStatus.OK, body, content_type)
            if path == "/api/config":
                return self._json(HTTPStatus.OK, app.config())
            if path == "/api/example.xlsx":
                disposition = 'attachment; filename="tyre-pickups-example.xlsx"'
                return self._send(
                    HTTPStatus.OK, example_workbook(), XLSX, {"Content-Disposition": disposition}
                )
            if path.startswith("/api/jobs/"):
                job = app.jobs.get(path.removeprefix("/api/jobs/"))
                if job is None:
                    return self._json(HTTPStatus.NOT_FOUND, {"error": "Unknown planning run."})
                return self._json(HTTPStatus.OK, job)
            return self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

        def do_POST(self):
            if not self._host_allowed():
                return self._json(HTTPStatus.FORBIDDEN, {"error": "Unknown host."})
            path = urlsplit(self.path).path
            if path not in ("/api/plan", "/api/demo"):
                return self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
            # Other websites cannot send JSON here without a CORS preflight, which is refused.
            content_type = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if content_type != "application/json":
                return self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Send JSON."})
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self._json(HTTPStatus.LENGTH_REQUIRED, {"error": "Missing length."})
            if not 0 <= length <= MAX_BODY_BYTES:
                return self._json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "The workbook is too large."}
                )
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON."})
            if path == "/api/demo":
                return self._json(HTTPStatus.OK, demo_plan())
            try:
                job_id = app.start_plan(payload)
            except ValueError as error:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return self._json(HTTPStatus.ACCEPTED, {"job": job_id})

        def _host_allowed(self):
            # Refuse DNS-rebinding requests that reach this port under another host name.
            port = self.server.server_address[1]
            allowed = {f"localhost:{port}", f"127.0.0.1:{port}", f"[::1]:{port}"}
            return self.headers.get("Host", "") in allowed

        def _json(self, status, payload):
            self._send(status, json.dumps(payload).encode("utf-8"), "application/json")

        def _send(self, status, body, content_type, headers=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

    return Handler


def create_server(app, port=DEFAULT_PORT):
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))


def serve(port=DEFAULT_PORT, open_browser=True):
    app = App()
    try:
        server = create_server(app, port)
    except OSError:
        if port != DEFAULT_PORT:
            raise SystemExit(f"Port {port} is not available. Choose another with --port.") from None
        server = create_server(app, 0)
    url = f"http://localhost:{server.server_address[1]}/"
    print(f"Tyre Route Optimizer is running at {url}", flush=True)
    if not app.config()["liveReady"]:
        print("No GOOGLE_MAPS_API_KEY found: live planning is off; the offline demo works.")
    print("Press Ctrl+C to stop.", flush=True)
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0
