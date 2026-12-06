"""Google Maps adapter: Geocoding API for addresses, Routes API for driving times and shapes.

Network clients are constructed only on request.
"""

import json
import math
import os
import re
import urllib.error
import urllib.request
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

from .domain import _integer

ROUTE_MATRIX_URL = "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix"
ROUTE_MATRIX_FIELDS = "originIndex,destinationIndex,status,condition,duration"
# A traffic-unaware Routes API matrix allows at most 625 elements per request (25 x 25).
MAX_MATRIX_SIDE = 25
ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
ROUTE_FIELDS = "routes.distanceMeters,routes.polyline.encodedPolyline"
# A single Routes API route may pass through at most 25 intermediate stops.
MAX_INTERMEDIATES = 25


def get_location(address, gmaps):
    results = gmaps.geocode(address, region="ch")
    if not results:
        raise ValueError(f"Google Maps could not locate: {address}")
    result = results[0]
    if result.get("partial_match"):
        raise ValueError(f"Google Maps found only a partial address match. Check: {address}")
    try:
        location = result["geometry"]["location"]
        lat, lng = float(location["lat"]), float(location["lng"])
        if (
            not math.isfinite(lat)
            or not math.isfinite(lng)
            or not -90 <= lat <= 90
            or not -180 <= lng <= 180
        ):
            raise ValueError()
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError(f"Google Maps returned invalid coordinates for: {address}") from None
    return f"{lat},{lng}"


def fetch_time_matrix(locations, client, max_batch_size=MAX_MATRIX_SIDE):
    """Driving seconds between all locations, requested in blocks of origins x destinations."""
    size = len(locations)
    if not size:
        raise ValueError("There are no locations to route.")
    batch_size = _integer(max_batch_size, "Maps batch size", 1, MAX_MATRIX_SIDE)
    matrix = [[0] * size for _ in range(size)]
    for row in range(0, size, batch_size):
        origins = locations[row : row + batch_size]
        for column in range(0, size, batch_size):
            destinations = locations[column : column + batch_size]
            elements = client.compute_route_matrix(origins, destinations)
            _fill_block(matrix, elements, row, len(origins), column, len(destinations))
    # No travel is needed to remain at the identical input location.
    for index in range(size):
        matrix[index][index] = 0
    return matrix


def _fill_block(matrix, elements, row, origin_count, column, destination_count):
    if not isinstance(elements, list):
        raise ValueError("Google Maps returned an incomplete driving-time matrix.")
    seen = set()
    for element in elements:
        if not isinstance(element, dict):
            raise ValueError("Google Maps returned an incomplete driving-time matrix.")
        # The Routes API omits zero-valued fields, so a missing index means index 0.
        pair = element.get("originIndex", 0), element.get("destinationIndex", 0)
        if (
            any(type(index) is not int for index in pair)
            or not 0 <= pair[0] < origin_count
            or not 0 <= pair[1] < destination_count
            or pair in seen
        ):
            raise ValueError("Google Maps returned an inconsistent driving-time matrix.")
        seen.add(pair)
        origin, target = row + pair[0], column + pair[1]
        if origin == target:
            continue
        status = element.get("status") or {}
        if not isinstance(status, dict):
            status = {"code": -1, "message": str(status)}
        if status.get("code", 0) or element.get("condition") != "ROUTE_EXISTS":
            reason = status.get("message") or element.get("condition") or "unknown status"
            raise ValueError(
                f"No driving route between locations {origin} and {target} (Google Maps: {reason})."
            )
        matrix[origin][target] = _duration_seconds(element.get("duration"))
    if len(seen) != origin_count * destination_count:
        raise ValueError("Google Maps returned an incomplete driving-time matrix.")


def _duration_seconds(value):
    """Parse a Routes API duration such as '754s'; a fraction rounds up conservatively."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)s", value) if isinstance(value, str) else None
    if match is None:
        raise ValueError("Google Maps returned a driving route without a valid duration.")
    return int(Decimal(match.group(1)).to_integral_value(rounding=ROUND_CEILING))


def _waypoint(location):
    parts = location.split(",") if isinstance(location, str) else location
    try:
        lat, lng = (float(value) for value in parts)
    except (TypeError, ValueError):
        raise ValueError(f"Invalid map coordinates: {location}") from None
    return {"location": {"latLng": {"latitude": lat, "longitude": lng}}}


def decode_polyline(encoded):
    """Decode a Google encoded polyline into (latitude, longitude) pairs."""
    if not isinstance(encoded, str):
        raise ValueError("Google Maps returned an invalid route line.")
    points, index, lat, lng = [], 0, 0, 0
    while index < len(encoded):
        deltas = []
        for _ in range(2):
            result = shift = 0
            while True:
                if index >= len(encoded):
                    raise ValueError("Google Maps returned an invalid route line.")
                chunk = ord(encoded[index]) - 63
                index += 1
                if not 0 <= chunk < 64:
                    raise ValueError("Google Maps returned an invalid route line.")
                result |= (chunk & 0x1F) << shift
                shift += 5
                if chunk < 0x20:
                    break
            deltas.append(~(result >> 1) if result & 1 else result >> 1)
        lat += deltas[0]
        lng += deltas[1]
        points.append((round(lat / 1e5, 5), round(lng / 1e5, 5)))
    return points


def _routes_error(status_code, payload):
    """Summarise a Routes API error body, such as a disabled API or missing billing."""
    try:
        body = json.loads(payload)
        if isinstance(body, list):
            body = body[0]
        error = body["error"]
        message = str(error.get("message", "")).strip()
        reasons = [
            detail["reason"]
            for detail in error.get("details", [])
            if isinstance(detail, dict) and detail.get("reason")
        ]
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        message, reasons = "", []
    text = f"Google Maps Routes API request failed (HTTP {status_code})"
    detail = " ".join(part for part in (message, f"[{reasons[0]}]" if reasons else "") if part)
    if detail:
        text += f": {detail}"
    if status_code == 403:
        text += " Check that the Routes API is enabled for the project and allowed for this key."
    return text


class MapsClient:
    """Geocoding through the googlemaps package; driving times and shapes via the Routes API."""

    def __init__(self, api_key, timeout=15):
        import googlemaps

        self._api_key = api_key
        self._timeout = timeout
        self._geocoder = googlemaps.Client(
            key=api_key, timeout=timeout, retry_timeout=30, retry_over_query_limit=False
        )

    def geocode(self, address, **kwargs):
        return self._geocoder.geocode(address, **kwargs)

    def compute_route_matrix(self, origins, destinations):
        """One Routes API matrix request; travel times without live traffic."""
        body = {
            "origins": [{"waypoint": _waypoint(point)} for point in origins],
            "destinations": [{"waypoint": _waypoint(point)} for point in destinations],
            "travelMode": "DRIVE",
            "routingPreference": "TRAFFIC_UNAWARE",
        }
        return self._post(ROUTE_MATRIX_URL, body, ROUTE_MATRIX_FIELDS)

    def compute_route_path(self, points):
        """Road shape and length through the points in this order, for drawing a planned route."""
        if len(points) < 2:
            raise ValueError("A route needs at least two points.")
        path, distance, start = [], 0, 0
        while start < len(points) - 1:
            end = min(start + MAX_INTERMEDIATES + 1, len(points) - 1)
            body = {
                "origin": _waypoint(points[start]),
                "destination": _waypoint(points[end]),
                "intermediates": [_waypoint(point) for point in points[start + 1 : end]],
                "travelMode": "DRIVE",
                "routingPreference": "TRAFFIC_UNAWARE",
                "polylineQuality": "HIGH_QUALITY",
            }
            response = self._post(ROUTES_URL, body, ROUTE_FIELDS)
            routes = response.get("routes") if isinstance(response, dict) else None
            if not routes:
                raise ValueError("Google Maps found no road route through the planned stops.")
            try:
                segment = decode_polyline(routes[0]["polyline"]["encodedPolyline"])
                distance += _integer(routes[0].get("distanceMeters", 0), "Route distance")
            except (KeyError, TypeError, AttributeError):
                raise ValueError("Google Maps returned an incomplete road route.") from None
            # Consecutive segments share their joining stop.
            path.extend(segment[1:] if path else segment)
            start = end
        return {"path": path, "distance_meters": distance}

    def _post(self, url, body, field_mask):
        request = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Goog-Api-Key": self._api_key,
                "X-Goog-FieldMask": field_mask,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                payload = response.read()
        except urllib.error.HTTPError as error:
            raise ValueError(_routes_error(error.code, error.read())) from None
        try:
            return json.loads(payload)
        except ValueError:
            raise ValueError("Google Maps returned an unreadable Routes API response.") from None


def load_api_key():
    for name in ("GOOGLE_MAPS_API_KEY", "GOOGLE_API_KEY"):
        if os.environ.get(name, "").strip():
            return os.environ[name].strip()
    roots = [Path.cwd()]
    for root in roots:
        path = root / ".env"
        if not path.is_file():
            continue
        for line in path.read_text().splitlines():
            name, separator, value = line.strip().partition("=")
            if separator and name.strip() in ("GOOGLE_MAPS_API_KEY", "GOOGLE_API_KEY"):
                value = value.strip().strip("\"'")
                if value:
                    return value
    raise ValueError("Google Maps is not configured. Set GOOGLE_MAPS_API_KEY or add it to .env.")


def create_maps_client():
    return MapsClient(load_api_key())


def _safe_error(error):
    message = str(error)
    # A request exception may contain a complete URL. Do not display credentials.
    message = re.sub(r"AIza[\w-]+", "[redacted]", message)
    message = re.sub(r"([?&]key=)[^&\s]+", r"\1[redacted]", message)
    if isinstance(error, ValueError):
        return message
    return (
        "The planning request failed. Check your internet connection and Google Maps access. "
        + message[:500]
    )
