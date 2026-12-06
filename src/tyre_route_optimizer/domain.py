"""Domain validation and independently recomputed route feasibility."""

from collections import Counter
from decimal import ROUND_CEILING, Decimal, InvalidOperation

from .models import RouteSummary, RoutingData

CAPACITY = 95


def _decimal(value: object, label: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a number.")
    try:
        result = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ValueError(f"{label} must be a number.") from None
    if not result.is_finite():
        raise ValueError(f"{label} must be a finite number.")
    return result


def _integer(value: object, label: str, minimum: int = 0, maximum: int = 10**12) -> int:
    number = _decimal(value, label)
    if number != number.to_integral_value() or not minimum <= number <= maximum:
        raise ValueError(f"{label} must be a whole number between {minimum} and {maximum}.")
    return int(number)


def minutes_to_seconds(value: object, label: str = "ServiceTime") -> int:
    minutes = _decimal(value, label)
    if minutes < 0 or minutes > 10**6:
        raise ValueError(f"{label} must be nonnegative and no greater than 1000000 minutes.")
    # Decimal avoids binary-float rounding; a subsecond remainder is conservative.
    return int((minutes * 60).to_integral_value(rounding=ROUND_CEILING))


def _validated_data(data: RoutingData) -> RoutingData:
    try:
        names = list(data["names"])
        addresses = list(data["addresses"])
        services = list(data["service_seconds"])
        quantities = list(data["quantities"])
        travel = [list(row) for row in data["travel_seconds"]]
    except (KeyError, TypeError):
        raise ValueError("Route input data are incomplete.") from None
    size = len(names)
    if size < 2:
        raise ValueError("There are no pickup locations to route.")
    if any(len(values) != size for values in (addresses, services, quantities, travel)) or any(
        len(row) != size for row in travel
    ):
        raise ValueError("Route input lengths and driving-time matrix do not match.")
    services = [_integer(value, "Service duration in seconds") for value in services]
    quantities = [
        _integer(value, "Tyre quantity", 0 if index == 0 else 1)
        for index, value in enumerate(quantities)
    ]
    if quantities[0] != 0 or services[0] != 0:
        raise ValueError("The depot must have zero tyres and zero service time.")
    for index, quantity in enumerate(quantities):
        if quantity > CAPACITY:
            raise ValueError(
                f"{names[index]} has {quantity} tyres, exceeding the {CAPACITY}-tyre capacity."
            )
    travel = [[_integer(value, "Driving duration in seconds") for value in row] for row in travel]
    if any(travel[index][index] != 0 for index in range(size)):
        raise ValueError("Driving time from a location to itself must be zero.")
    return {
        "names": names,
        "addresses": addresses,
        "service_seconds": services,
        "quantities": quantities,
        "travel_seconds": travel,
    }


def _route_totals(data: RoutingData, nodes: list[int], buffer_seconds: int) -> RouteSummary:
    travel = sum(data["travel_seconds"][a][b] for a, b in zip(nodes, nodes[1:]))
    service = sum(data["service_seconds"][node] + buffer_seconds for node in nodes[1:-1])
    return {
        "nodes": nodes,
        "load": sum(data["quantities"][node] for node in nodes[1:-1]),
        "travel_seconds": travel,
        "service_seconds": service,
        "total_seconds": travel + service,
    }


def validate_routes(
    data: RoutingData,
    routes: list[RouteSummary],
    max_seconds: int,
    buffer_seconds: int,
) -> list[RouteSummary]:
    """Recompute all visits, loads and times independently of ORTools callbacks."""
    data = _validated_data(data)
    max_seconds = _integer(max_seconds, "Daily time limit", 1)
    buffer_seconds = _integer(buffer_seconds, "Buffer duration")
    visited = []
    checked = []
    for route in routes:
        nodes = route.get("nodes") if isinstance(route, dict) else None
        if not isinstance(nodes, list) or len(nodes) < 2 or nodes[0] != 0 or nodes[-1] != 0:
            raise ValueError("A returned route does not start and finish at the depot.")
        for node in nodes:
            if type(node) is not int or not 0 <= node < len(data["names"]):
                raise ValueError("A returned route contains an invalid pickup location.")
        if 0 in nodes[1:-1]:
            raise ValueError("A returned route contains an unexpected intermediate depot visit.")
        totals = _route_totals(data, nodes, buffer_seconds)
        if totals["load"] > CAPACITY:
            raise ValueError(
                "A returned route exceeds vehicle capacity; no plan will be displayed."
            )
        if totals["total_seconds"] > max_seconds:
            raise ValueError(
                "A returned route exceeds the daily time limit; no plan will be displayed."
            )
        for name in ("load", "travel_seconds", "service_seconds", "total_seconds"):
            if name in route and (type(route[name]) is not int or route[name] != totals[name]):
                raise ValueError("A returned route contains inconsistent load or time totals.")
        visited.extend(nodes[1:-1])
        if len(nodes) > 2:
            checked.append(totals)
    if Counter(visited) != Counter(range(1, len(data["names"]))):
        raise ValueError("Every pickup must appear exactly once; no plan will be displayed.")
    return checked
