"""Repeatable offline demonstration using fictional pickups and travel times."""

import json
from importlib.resources import files
from pathlib import Path

from .domain import CAPACITY, validate_routes
from .solver import build_solution


def load_demo(path=None):
    text = (
        Path(path).read_text(encoding="utf-8")
        if path is not None
        else files("tyre_route_optimizer").joinpath("data/demo.json").read_text(encoding="utf-8")
    )
    fixture = json.loads(text)
    if fixture.get("synthetic") is not True:
        raise ValueError("The offline demonstration requires an explicitly synthetic fixture.")
    return fixture


def solve_demo(path=None):
    """The synthetic fixture and its checked, repeatable plan."""
    fixture = load_demo(path)
    data, settings = fixture["data"], fixture["settings"]
    result = build_solution(data, **settings, deterministic=True)
    result["routes"].sort(key=lambda route: tuple(route["nodes"]))
    validate_routes(data, result["routes"], settings["max_seconds"], settings["buffer_seconds"])
    return fixture, result


def run_demo(path=None):
    fixture, result = solve_demo(path)
    data, settings = fixture["data"], fixture["settings"]
    return {
        "synthetic": True,
        "search": "deterministic first-solution construction",
        "capacity": CAPACITY,
        "settings": settings,
        "locations": [{"node": node, "name": name} for node, name in enumerate(data["names"])],
        **result,
    }
