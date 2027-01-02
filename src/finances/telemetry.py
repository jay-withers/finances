"""Logging to stdout, as JSON on Cloud Run so Cloud Logging reads each line's severity.

Errors and page timings also go to Sentry, if it is set up.
"""

from __future__ import annotations

import json
import logging
import os
import sys

from appkit import sentry

from .settings import on_cloud_run, optional_secret, settings

# Stopping: how long open requests get, then the flush. Cloud Run allows 10 in all.
REQUESTS_SECONDS = 6
FLUSH_SECONDS = 3

logger = logging.getLogger(__name__)

# Chatty at INFO and say nothing useful about the household's money.
_NOISY = ("httpx", "httpcore", "google.auth", "urllib3")


class _CloudFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # The base class appends the traceback, keeping it in the same entry.
        return json.dumps(
            {
                "severity": record.levelname,
                "message": super().format(record),
                "logger": record.name,
            }
        )


def configure() -> None:
    """Send every logger to stdout. A service or job on Cloud Run gets JSON."""
    handler = logging.StreamHandler(sys.stdout)
    if on_cloud_run():
        handler.setFormatter(_CloudFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s %(message)s"))
    logging.basicConfig(
        level=getattr(logging, settings().log_level.upper(), logging.INFO), handlers=[handler]
    )
    for noisy in _NOISY:
        logging.getLogger(noisy).setLevel(logging.WARNING)


def send_errors(job: str = "") -> None:
    """Send our errors and page timings to Sentry, from Cloud Run only.

    `job` names a scheduled job, which sends only errors.
    """
    if not on_cloud_run():
        return
    try:
        dsn = optional_secret("SENTRY-DSN") or ""
    except Exception as exc:
        # The type alone: a message could quote the DSN.
        logger.warning("Sentry is off: %s", type(exc).__name__)
        return
    sentry.configure(
        service="finances",
        version=os.environ.get("IMAGE_TAG", "").strip() or "unknown",
        cloud="gcp",
        environment=settings().environment,
        dsn=dsn,
        # The MCP SDK catches a crashed tool and logs it itself.
        loggers=["finances", "mcp.server.mcpserver"],
        job=job,
        timings=True,
    )
