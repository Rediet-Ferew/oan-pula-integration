"""The Gen 2 routes, on the service's own app. Same paths Pula already calls."""
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from ..config import get_settings
from ..crosswalk.locations import LocationsUnavailable
from ..setup import ensure_ready
from .routes_admin import dashboard_router
from .routes_admin import router as admin_router
from .routes_imports import router as imports_router
from .routes_status import router as status_router


def install(app: FastAPI) -> None:
    """Call before the app's other routes are added: the first route that matches a path wins."""

    @app.middleware("http")
    async def limit_body(request: Request,
                         call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > get_settings().max_request_bytes:
            return JSONResponse(status_code=413, content={"detail": "Request is too large."})
        return await call_next(request)

    @app.exception_handler(LocationsUnavailable)
    async def locations_unavailable(request: Request, error: Exception) -> JSONResponse:
        return JSONResponse(status_code=503, headers={"Retry-After": "60"}, content={
            "detail": "The registry's Master Data cannot be read now. Send the batch again later."})

    app.include_router(imports_router)
    app.include_router(status_router)
    app.include_router(admin_router)
    app.include_router(dashboard_router)
    app.router.on_startup.append(ensure_ready)
