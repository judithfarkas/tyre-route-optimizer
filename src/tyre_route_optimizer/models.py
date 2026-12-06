"""Data exchanged between input adapters, the solver and the interface."""

from typing import NotRequired, TypedDict


class PickupData(TypedDict):
    """Depot at index zero, followed by one entry per pickup."""

    names: list[str]
    addresses: list[str]
    service_seconds: list[int]
    quantities: list[int]


class RoutingData(PickupData):
    travel_seconds: list[list[int]]
    locations: NotRequired[list[str]]


class RouteSummary(TypedDict):
    nodes: list[int]
    load: int
    travel_seconds: int
    service_seconds: int
    total_seconds: int


class RoutingResult(TypedDict):
    routes: list[RouteSummary]
    total_load: int
    total_travel_seconds: int
    total_service_seconds: int
    total_seconds: int
