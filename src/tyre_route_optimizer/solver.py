"""Capacitated routing with exact integer-second time constraints."""

from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from .domain import CAPACITY, _integer, _route_totals, _validated_data, validate_routes
from .models import RoutingData, RoutingResult


def build_solution(
    data: RoutingData,
    max_days: int,
    max_seconds: int,
    solve_seconds: int,
    buffer_seconds: int,
    *,
    deterministic: bool = False,
) -> RoutingResult:
    data = _validated_data(data)
    max_days = _integer(max_days, "Maximum number of days", 1, 20)
    max_seconds = _integer(max_seconds, "Daily time limit", 1)
    solve_seconds = _integer(solve_seconds, "Solver time limit", 1, 600)
    buffer_seconds = _integer(buffer_seconds, "Buffer duration")
    days = min(max_days, len(data["names"]) - 1)
    if sum(data["quantities"]) > days * CAPACITY:
        raise ValueError(
            "The total tyre quantity exceeds the capacity available across the selected days."
        )
    manager = pywrapcp.RoutingIndexManager(len(data["names"]), days, 0)
    routing = pywrapcp.RoutingModel(manager)
    travel = data["travel_seconds"]
    quantities = data["quantities"]
    service = [
        value + (buffer_seconds if index else 0)
        for index, value in enumerate(data["service_seconds"])
    ]

    def travel_callback(from_index, to_index):
        return travel[manager.IndexToNode(from_index)][manager.IndexToNode(to_index)]

    def demand_callback(from_index):
        return quantities[manager.IndexToNode(from_index)]

    def time_callback(from_index, to_index):
        origin, destination = manager.IndexToNode(from_index), manager.IndexToNode(to_index)
        return travel[origin][destination] + service[origin]

    travel_id = routing.RegisterTransitCallback(travel_callback)
    routing.SetArcCostEvaluatorOfAllVehicles(travel_id)
    demand_id = routing.RegisterUnaryTransitCallback(demand_callback)
    routing.AddDimensionWithVehicleCapacity(demand_id, 0, [CAPACITY] * days, True, "Capacity")
    time_id = routing.RegisterTransitCallback(time_callback)
    routing.AddDimension(time_id, 0, max_seconds, True, "Time")
    parameters = pywrapcp.DefaultRoutingSearchParameters()
    parameters.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    parameters.local_search_metaheuristic = (
        routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    )
    parameters.time_limit.seconds = solve_seconds
    if deterministic:
        # Fixed construction search makes the offline example repeatable.
        # Live planning retains the bounded guided local search above.
        parameters.solution_limit = 1
    solution = routing.SolveWithParameters(parameters)
    if solution is None:
        raise ValueError(
            "No feasible plan was found within the search time. Increase the days, "
            "daily time limit or search time, and check the pickup quantities."
        )
    routes = []
    for day in range(days):
        index = routing.Start(day)
        nodes = [0]
        while not routing.IsEnd(index):
            index = solution.Value(routing.NextVar(index))
            nodes.append(manager.IndexToNode(index))
        if len(nodes) > 2:
            routes.append(_route_totals(data, nodes, buffer_seconds))
    routes = validate_routes(data, routes, max_seconds, buffer_seconds)
    if len(routes) > max_days:
        raise ValueError("The returned plan exceeds the maximum number of days.")
    return {
        "routes": routes,
        "total_load": sum(route["load"] for route in routes),
        "total_travel_seconds": sum(route["travel_seconds"] for route in routes),
        "total_service_seconds": sum(route["service_seconds"] for route in routes),
        "total_seconds": sum(route["total_seconds"] for route in routes),
    }
