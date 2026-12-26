"""Count and time requests by route, so IDs never become metric labels."""

import time

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from ..services import metrics


def route_label(request: Request) -> str:
    """Full path with parameter values replaced by their names."""
    if request.scope.get("route") is None:
        return "unmatched"
    segments = request.url.path.split("/")
    for name, value in request.path_params.items():
        for index, segment in enumerate(segments):
            if segment == str(value):
                segments[index] = "{" + name + "}"
                break
    return "/".join(segments)


class MetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = route_label(request)
            metrics.HTTP_REQUESTS.labels(request.method, route, str(status)).inc()
            metrics.HTTP_SECONDS.labels(route).observe(time.perf_counter() - started)
