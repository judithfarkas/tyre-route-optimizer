"""Google Maps adapter. Network clients are constructed only on request."""

import math
import os
import re
from pathlib import Path

from .domain import _integer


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


def fetch_time_matrix(locations, gmaps, max_batch_size=25):
    size = len(locations)
    if not size:
        raise ValueError("There are no locations to route.")
    batch_size = _integer(max_batch_size, "Maps batch size", 1, 25)
    matrix = [[0] * size for _ in range(size)]
    for origin in range(size):
        for start in range(0, size, batch_size):
            destinations = locations[start : start + batch_size]
            response = gmaps.distance_matrix([locations[origin]], destinations, mode="driving")
            if response.get("status") != "OK":
                raise ValueError(
                    "Google Maps driving request failed ("
                    + str(response.get("status", "unknown status"))
                    + ")."
                )
            rows = response.get("rows")
            if not isinstance(rows, list) or len(rows) != 1:
                raise ValueError("Google Maps returned an incomplete driving-time matrix.")
            elements = rows[0].get("elements", [])
            if len(elements) != len(destinations):
                raise ValueError("Google Maps returned an incomplete driving-time matrix.")
            for offset, element in enumerate(elements):
                target = start + offset
                if element.get("status") != "OK":
                    raise ValueError(
                        f"No driving route between locations {origin} and {target} "
                        f"(Google Maps: {element.get('status', 'unknown status')})."
                    )
                value = element.get("duration", {}).get("value")
                if value is None:
                    raise ValueError("Google Maps returned a driving route without a duration.")
                matrix[origin][target] = _integer(value, "Google Maps duration in seconds")
    # No travel is needed to remain at the identical input location.
    for index in range(size):
        matrix[index][index] = 0
    return matrix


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
    import googlemaps

    return googlemaps.Client(
        key=load_api_key(), timeout=15, retry_timeout=30, retry_over_query_limit=False
    )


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
