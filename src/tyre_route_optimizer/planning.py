"""Planning pipeline behind the web interface: workbook, Google Maps, solver, view."""

from .demo import solve_demo
from .domain import CAPACITY, _integer
from .maps import _safe_error, create_maps_client, fetch_time_matrix, get_location
from .presentation import plan_view
from .solver import build_solution
from .spreadsheet import DEPOT_NAME, load_pickups

DEFAULTS = {
    "depot_name": DEPOT_NAME,
    "depot_address": "",
    "max_days": 15,
    "max_minutes": 500,
    "buffer_minutes": 15,
    "search_seconds": 5,
}
LIMITS = {
    "max_days": (1, 20, "Maximum number of days"),
    "max_minutes": (1, 800, "Maximum minutes per day"),
    "buffer_minutes": (0, 60, "Buffer per pickup"),
    "search_seconds": (1, 600, "Search time"),
}
TEXT_LIMIT = 300


def normalize_settings(raw):
    """Validate settings sent by the interface before any paid Maps request is made."""
    if not isinstance(raw, dict):
        raise ValueError("Planning settings are missing.")
    settings = {}
    for name, label in (("depot_name", "Depot name"), ("depot_address", "Depot address")):
        value = raw.get(name, DEFAULTS[name])
        if not isinstance(value, str) or len(value) > TEXT_LIMIT:
            raise ValueError(f"{label} must be text of at most {TEXT_LIMIT} characters.")
        settings[name] = value.strip()
    settings["depot_name"] = settings["depot_name"] or DEPOT_NAME
    for name, (minimum, maximum, label) in LIMITS.items():
        settings[name] = _integer(raw.get(name, DEFAULTS[name]), label, minimum, maximum)
    return settings


def plan_live(workbook, settings, *, client_factory=create_maps_client, progress=None):
    """Plan routes for an Excel workbook (path or file object) with live Google Maps data."""
    report = progress or (lambda message: None)
    report("Reading and validating the spreadsheet…")
    data = load_pickups(
        workbook, depot_name=settings["depot_name"], depot_address=settings["depot_address"]
    )
    if not settings["depot_address"]:
        raise ValueError("Enter a depot address before planning live routes.")
    if sum(data["quantities"]) > settings["max_days"] * CAPACITY:
        raise ValueError("The total tyre quantity exceeds capacity across the selected days.")
    client = client_factory()
    locations = []
    for number, address in enumerate(data["addresses"], start=1):
        report(f"Locating address {number} of {len(data['addresses'])}…")
        locations.append(get_location(address, client))
    report("Retrieving driving times…")
    data["travel_seconds"] = fetch_time_matrix(locations, client)
    data["locations"] = locations
    report("Finding routes…")
    buffer_seconds = settings["buffer_minutes"] * 60
    result = build_solution(
        data,
        settings["max_days"],
        settings["max_minutes"] * 60,
        settings["search_seconds"],
        buffer_seconds,
    )
    report("Drawing the routes…")
    shapes, warnings = {}, []
    for index, route in enumerate(result["routes"]):
        try:
            shapes[index] = client.compute_route_path([locations[node] for node in route["nodes"]])
        except Exception as error:  # Road shapes only decorate a plan that is already checked.
            warnings.append(
                "Road shapes are unavailable, so the map joins stops with straight lines. "
                + _safe_error(error)
            )
            break
    return plan_view(data, result, buffer_seconds, shapes, warnings)


def demo_plan():
    """The offline demonstration in the same shape as a live plan, without map positions."""
    fixture, result = solve_demo()
    view = plan_view(
        fixture["data"],
        result,
        fixture["settings"]["buffer_seconds"],
        warnings=[
            "Offline demo: fictional garages and synthetic travel times, so there is no map. "
            "Upload a workbook to plan real routes."
        ],
    )
    view["synthetic"] = True
    return view
