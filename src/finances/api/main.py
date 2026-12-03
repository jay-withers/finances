"""The application: one FastAPI app, server-rendered, no build step.

Served by uvicorn as a single process behind `max_replicas = 1`. There is no SPA
and no second container — market-agent's two-image split exists because its
dashboard is a real React build, and nothing here needs one.

**`/healthz` and `/readyz` are different on purpose.** Container Apps uses the
liveness probe to decide whether to restart the container. If that probe touched
storage, a blob blip would restart every replica and turn a brief outage into a
crash loop. So `/healthz` answers from memory alone, and `/readyz` is the one
that reaches the document.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from appkit import csrf, headers, health
from appkit.integrity import IntegrityError
from fastapi import Depends, FastAPI, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException

from ..settings import secret, settings
from . import deps, forms, routes

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Resolve the passcode once when the process starts.

    `secret` is cached after this call, so a changed Key Vault value takes
    effect on the next container start rather than on an arbitrary first
    request. Storage remains lazy: a brief blob outage should fail a request,
    not prevent the app starting.
    """
    if settings().require_passcode:
        secret("APP-PASSCODE")
    yield


def _ready() -> None:
    """Readiness: the cheapest read that proves storage is reachable."""
    from .. import store

    store.load()


def _wants_page(request: Request) -> bool:
    """Whether a browser is asking, rather than a probe, a script or a test."""
    return "text/html" in request.headers.get("accept", "")


def create_app() -> FastAPI:
    cfg = settings()
    app = FastAPI(
        title="finances",
        description="Household savings pots, commitments, renewals and wealth.",
        lifespan=lifespan,
        # No interactive docs: this serves HTML to one household, and an OpenAPI
        # page is surface area behind the same passcode for no benefit.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    # Before headers, so a cross-site refusal carries the security headers too.

    csrf.install(app)

    headers.install(app)

    # /healthz from memory (reporting IMAGE_TAG as `version` for the smoke
    # test), /readyz through a real read of storage: see the module docstring.
    health.install(app, environment=cfg.environment, ready=_ready)

    # Login is the one route outside the gate, for obvious reasons.
    app.include_router(routes.public)
    app.include_router(routes.router, dependencies=[Depends(deps.require_session)])

    async def refuse(
        request: Request, message: str, status_code: int, *, detail: str = "", part: str = ""
    ) -> Response:
        """Say why a form wasn't saved: on the form itself in a browser, with
        what was typed kept, and as JSON to anything else."""
        if not _wants_page(request):
            return JSONResponse(status_code=status_code, content={"detail": detail or message})
        posted = await forms.posted(request)
        # In a thread, as FastAPI runs the pages: it reads storage.
        return await run_in_threadpool(
            routes.refused_page, request, posted, message, status_code, part
        )

    @app.exception_handler(routes.ConflictResponse)
    async def _conflict(request: Request, exc: routes.ConflictResponse) -> Response:
        """A write that lost a race, after the one retry in `store.update`.

        Surfaced rather than swallowed: whoever typed it needs to know it was
        not recorded, because they are the only one who can re-enter it.
        """
        return await refuse(
            request,
            "Someone else was saving at the same moment, so this was not saved. Try again.",
            status.HTTP_409_CONFLICT,
            detail=str(exc),
        )

    @app.exception_handler(forms.InvalidInput)
    async def _invalid(request: Request, exc: forms.InvalidInput) -> Response:
        """A form value refused before anything was written."""
        return await refuse(request, str(exc), exc.status_code, part=exc.part)

    @app.exception_handler(IntegrityError)
    async def _broken(request: Request, exc: IntegrityError) -> Response:
        """A change `store.save` refused because the document would break one
        of its rules: a route bug the route-level checks missed. Nothing was
        written. The detail names ids and indexes, never amounts."""
        logger.error("write refused: %s", exc)
        return await refuse(request, f"Not saved: {exc}", status.HTTP_422_UNPROCESSABLE_CONTENT)

    @app.exception_handler(RequestValidationError)
    async def _incomplete(request: Request, exc: RequestValidationError) -> Response:
        """A post without a field its page always sends."""
        if not _wants_page(request):
            return await request_validation_exception_handler(request, exc)
        return await refuse(
            request,
            "That form wasn't complete, so it was not saved. Try again.",
            status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    @app.exception_handler(HTTPException)
    async def _http(request: Request, exc: HTTPException) -> Response:
        """An address that isn't a page. A redirect to sign in comes this way
        too, and is left alone."""
        if exc.status_code < status.HTTP_400_BAD_REQUEST or not _wants_page(request):
            return await http_exception_handler(request, exc)
        section = request.url.path.split("/")[1]
        if (
            exc.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
            # Not HEAD, which the section's own page refuses too.
            and request.method == "GET"
            and section in routes.SECTIONS
        ):
            # A form's own address, opened by hand or by reopening a tab that
            # was left on a refused form.
            return RedirectResponse(f"/{section}", status_code=status.HTTP_303_SEE_OTHER)
        message = (
            "There is no page at this address."
            if exc.status_code == status.HTTP_404_NOT_FOUND
            else "That address can't be opened."
        )
        return routes.message_page(request, message, exc.status_code)

    return app


app = create_app()
