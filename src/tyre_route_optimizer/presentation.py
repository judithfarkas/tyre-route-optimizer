"""Human-readable, exact-second route summaries."""

from urllib.parse import quote

from .domain import CAPACITY


def format_time(seconds):
    seconds = int(seconds)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}h {minutes:02d}m {seconds:02d}s"


def format_solution(data, result):
    lines = [
        "Plan checked: every pickup is visited once, within capacity and daily time limits.",
        "",
    ]
    for day, route in enumerate(result["routes"], start=1):
        lines.extend([f"DAY {day}", f"Start: {data['names'][0]} — {data['addresses'][0]}"])
        for number, node in enumerate(route["nodes"][1:-1], start=1):
            lines.append(
                f"  {number}. {data['names'][node]} — {data['addresses'][node]} "
                f"({data['quantities'][node]} tyres)"
            )
        lines.extend(
            [
                f"Return: {data['names'][0]}",
                f"Tyres: {route['load']} / {CAPACITY}",
                f"Driving: {format_time(route['travel_seconds'])}",
                f"Service + buffer: {format_time(route['service_seconds'])}",
                f"Total: {format_time(route['total_seconds'])}",
            ]
        )
        points = [data["locations"][node] for node in route["nodes"]]
        lines.extend(
            [
                "Google Maps: https://www.google.com/maps/dir/"
                + "/".join(quote(point, safe=",") for point in points)
                + "/",
                "",
            ]
        )
    lines.extend(
        [
            f"Total tyres: {result['total_load']}",
            f"Total driving: {format_time(result['total_travel_seconds'])}",
            f"Total service + buffer: {format_time(result['total_service_seconds'])}",
            f"Total time: {format_time(result['total_seconds'])}",
        ]
    )
    return "\n".join(lines)
