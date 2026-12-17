"""Domain errors, each mapped to an HTTP status and a stable error code."""


class PlannerError(Exception):
    status_code = 400
    code = "planner_error"

    def __init__(self, message: str, **details):
        super().__init__(message)
        self.message = message
        self.details = details

    def as_dict(self) -> dict:
        body = {"code": self.code, "message": self.message}
        if self.details:
            body["details"] = self.details
        return body


class LocationNotFound(PlannerError):
    status_code = 404
    code = "location_not_found"


class LocationOutsideUSA(PlannerError):
    status_code = 400
    code = "location_outside_usa"


class RouteNotFound(PlannerError):
    status_code = 422
    code = "route_not_found"


class TripInfeasible(PlannerError):
    """A stretch of the route is longer than the vehicle range with no station in between."""

    status_code = 422
    code = "trip_infeasible"


class UpstreamServiceError(PlannerError):
    status_code = 502
    code = "upstream_unavailable"
