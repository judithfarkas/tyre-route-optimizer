"""Route schedules, Google Maps links and human-readable summaries, all in exact seconds."""

from urllib.parse import urlencode

from .domain import CAPACITY

MAPS_DIRECTIONS_URL = "https://www.google.com/maps/dir/?"
# Google Maps directions links accept at most nine waypoints between origin and destination.
MAPS_LINK_WAYPOINTS = 9


def format_time(seconds):
    seconds = int(seconds)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}h {minutes:02d}m {seconds:02d}s"


def google_maps_links(points):
    """Driving-directions links through "lat,lng" points in order; long routes are split."""
    links = []
    start = 0
    while start < len(points) - 1:
        end = min(start + MAPS_LINK_WAYPOINTS + 1, len(points) - 1)
        query = {
            "api": "1",
            "origin": points[start],
            "destination": points[end],
            "travelmode": "driving",
        }
        if end - start > 1:
            query["waypoints"] = "|".join(points[start + 1 : end])
        links.append(MAPS_DIRECTIONS_URL + urlencode(query, safe=","))
        start = end
    return links


def route_stops(data, nodes, buffer_seconds):
    """Arrival and departure of every pickup, in seconds after leaving the depot.

    Returns the stops and the moment the vehicle is back at the depot, which equals the
    route's total time: driving plus service plus buffer, exactly as the solver counts it.
    """
    travel, service = data["travel_seconds"], data["service_seconds"]
    stops, clock = [], 0
    for previous, node in zip(nodes[:-2], nodes[1:-1]):
        clock += travel[previous][node]
        arrival = clock
        clock += service[node] + buffer_seconds
        stops.append(
            {
                "node": node,
                "drive_seconds": travel[previous][node],
                "arrival_seconds": arrival,
                "departure_seconds": clock,
            }
        )
    return stops, clock + travel[nodes[-2]][nodes[-1]]


def _position(location):
    lat, lng = (float(value) for value in location.split(","))
    return {"lat": lat, "lng": lng}


def plan_view(data, result, buffer_seconds, shapes=None, warnings=()):
    """Everything the web interface shows about a checked plan, as JSON-ready values.

    `shapes` maps a route index to {"path": [(lat, lng), ...], "distance_meters": int}.
    """
    locations = data.get("locations")
    positions = [_position(location) for location in locations] if locations else None
    shapes = shapes or {}
    routes = []
    for index, route in enumerate(result["routes"]):
        nodes = route["nodes"]
        stops, return_seconds = route_stops(data, nodes, buffer_seconds)
        for stop in stops:
            node = stop["node"]
            stop.update(
                name=data["names"][node],
                address=data["addresses"][node],
                tyres=data["quantities"][node],
                position=positions[node] if positions else None,
            )
        shape = shapes.get(index)
        routes.append(
            {
                "day": index + 1,
                "load": route["load"],
                "travel_seconds": route["travel_seconds"],
                "service_seconds": route["service_seconds"],
                "total_seconds": route["total_seconds"],
                "return_drive_seconds": data["travel_seconds"][nodes[-2]][nodes[-1]],
                "return_seconds": return_seconds,
                "stops": stops,
                "path": [list(point) for point in shape["path"]] if shape else None,
                "distance_meters": shape["distance_meters"] if shape else None,
                "links": google_maps_links([locations[node] for node in nodes])
                if locations
                else [],
            }
        )
    distances = [route["distance_meters"] for route in routes]
    return {
        "capacity": CAPACITY,
        "depot": {
            "name": data["names"][0],
            "address": data["addresses"][0],
            "position": positions[0] if positions else None,
        },
        "routes": routes,
        "totals": {
            "pickups": len(data["names"]) - 1,
            "days": len(routes),
            "load": result["total_load"],
            "travel_seconds": result["total_travel_seconds"],
            "service_seconds": result["total_service_seconds"],
            "total_seconds": result["total_seconds"],
            "distance_meters": sum(distances) if routes and None not in distances else None,
        },
        "warnings": list(warnings),
        "text": format_solution(data, result),
    }


def format_solution(data, result):
    lines = [
        "Plan checked: every pickup is visited once, within capacity and daily time limits.",
        "",
    ]
    locations = data.get("locations")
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
        if locations:
            links = google_maps_links([locations[node] for node in route["nodes"]])
            for part, link in enumerate(links, start=1):
                label = "Google Maps" if len(links) == 1 else f"Google Maps ({part}/{len(links)})"
                lines.append(f"{label}: {link}")
        lines.append("")
    lines.extend(
        [
            f"Total tyres: {result['total_load']}",
            f"Total driving: {format_time(result['total_travel_seconds'])}",
            f"Total service + buffer: {format_time(result['total_service_seconds'])}",
            f"Total time: {format_time(result['total_seconds'])}",
        ]
    )
    return "\n".join(lines)
