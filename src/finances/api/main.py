"""The app. /healthz never touches storage, so a bucket blip can't restart it."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from appkit import csrf, headers, health
from appkit.integrity import IntegrityError
from appkit.mcp import BearerGate, session_manager
from appkit.sentry import flush
from fastapi import Depends, FastAPI, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from starlette.routing import Route

from .. import mcp, telemetry
from ..settings import optional_secret, secret, settings
from . import deps, forms, routes

logger = logging.getLogger(__name__)

# Short of the startup probe's minute, which a failing lookup can use up.
GOOGLE_WAIT_SECONDS = 10


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Resolve the sign-in secrets at startup; a changed one needs a restart."""
    try:
        if settings().require_passcode:
            secret("APP-PASSCODE")
            # Now, not in a request, or the first sign-in page waits for it.
            google = asyncio.create_task(run_in_threadpool(deps.google.available))
            await asyncio.wait({google}, timeout=GOOGLE_WAIT_SECONDS)
        async with app.state.mcp.run():
            yield
    finally:
        flush(telemetry.FLUSH_SECONDS * 1000)


def _ready() -> None:
    """Readiness: the cheapest read that proves storage is reachable."""
    from .. import store

    try:
        store.load()
    except Exception as exc:
        # appkit logs the message, and a parse error's can quote the document.
        raise RuntimeError(f"can't read the document: {type(exc).__name__}") from None


def _alias_probes(app: FastAPI) -> None:
    """Serve appkit's probes without the `z`: Cloud Run's front end reserves some such paths."""
    probes = {r.path: r.endpoint for r in app.routes if isinstance(r, APIRoute)}
    for name in ("health", "ready"):
        app.add_api_route(f"/{name}", probes[f"/{name}z"], include_in_schema=False)


def _wants_page(request: Request) -> bool:
    """Whether a browser is asking, rather than a probe, a script or a test."""
    return "text/html" in request.headers.get("accept", "")


def create_app() -> FastAPI:
    cfg = settings()
    app = FastAPI(
        title="finances",
        description="Household savings pots, commitments, renewals and wealth.",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    # Before headers, so a cross-site refusal carries the security headers too.

    csrf.install(app)

    headers.install(app)

    health.install(app, environment=cfg.environment, ready=_ready)
    _alias_probes(app)

    # Outside the routers: its own token, never the session cookie.
    app.state.mcp = session_manager("finances", instructions=mcp.INSTRUCTIONS, tools=mcp.TOOLS)
    gate = BearerGate(app.state.mcp.handle_request, lambda: optional_secret(mcp.TOKEN_SECRET))
    app.router.routes.append(Route("/mcp", gate))

    @app.middleware("http")
    async def _say_once(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """A confirmation is shown on the first page after its save, then dropped."""
        response = await call_next(request)
        if getattr(request.state, "notice_shown", False):
            response.delete_cookie(routes.NOTICE_COOKIE, **routes.notice_cookie_flags(request))
        return response

    app.include_router(routes.public)
    app.include_router(routes.router, dependencies=[Depends(deps.require_session)])

    async def refuse(
        request: Request, message: str, status_code: int, *, detail: str = "", part: str = ""
    ) -> Response:
        """Say why a form wasn't saved: on the form in a browser, as JSON to anything else."""
        if not _wants_page(request):
            return JSONResponse(status_code=status_code, content={"detail": detail or message})
        posted = await forms.posted(request)
        return await run_in_threadpool(
            routes.refused_page, request, posted, message, status_code, part
        )

    @app.exception_handler(routes.ConflictResponse)
    async def _conflict(request: Request, exc: routes.ConflictResponse) -> Response:
        """A write that lost a race: surfaced, as only the person can re-enter it."""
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
        """A change `store.save` refused as breaking the document's rules; nothing was written."""
        # The message can name a payday's month, so only the person saving is told it.
        lists = sorted({problem.split()[0].rstrip(":") for problem in exc.problems})
        logger.error("write refused: %d problem(s) in %s", len(exc.problems), ", ".join(lists))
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
        """An address that isn't a page. A redirect to sign in comes this way too."""
        if exc.status_code < status.HTTP_400_BAD_REQUEST or not _wants_page(request):
            return await http_exception_handler(request, exc)
        section = request.url.path.split("/")[1]
        if (
            exc.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
            # Not HEAD: before FastAPI 0.170 the section's own page refuses it too.
            and request.method == "GET"
            and section in routes.SECTIONS
        ):
            # A form's own address, opened by hand or by reopening a refused form's tab.
            return RedirectResponse(f"/{section}", status_code=status.HTTP_303_SEE_OTHER)
        message = (
            "There is no page at this address."
            if exc.status_code == status.HTTP_404_NOT_FOUND
            else "That address can't be opened."
        )
        # Checking who is signed in may look up a secret, which blocks.
        return await run_in_threadpool(routes.message_page, request, message, exc.status_code)

    return app


# Here as well as in `main()`: `--reload` serves from a child that only imports this.
telemetry.configure()
app = create_app()


def serving() -> FastAPI:
    """`app`, sending to Sentry. Only a server calls this, so importing the module sends nothing."""
    telemetry.send_errors()
    return app
