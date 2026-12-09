"""One entrypoint: `finances serve|import|seed|show|digest|selfcheck`.

`seed` refuses to run while STATE_CONTAINER_URL is set. Terraform sets only
`args`, never `command`.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
from datetime import date

from . import telemetry
from .settings import settings

logger = logging.getLogger("finances")


def _configure_logging() -> None:
    """Plain logging to stdout, which reaches both Log Analytics and App Insights."""
    logging.basicConfig(
        level=getattr(logging, settings().log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s %(message)s",
        stream=sys.stdout,
    )
    # Chatty at INFO and say nothing useful about the household's money.
    for noisy in (
        "httpx",
        "httpcore",
        "azure.core.pipeline.policies.http_logging_policy",
        "azure.identity",
    ):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _terminate(signum: int, _frame: object) -> None:
    """Turn SIGTERM into an exception, so `finally` blocks (and the telemetry flush) run."""
    raise SystemExit(f"terminated by signal {signum}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="finances")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the web application")
    # S104: Container Apps ingress reaches the container over the pod network.
    serve.add_argument("--host", default="0.0.0.0")  # noqa: S104
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--reload", action="store_true", help="reload on edit, for local work")

    load = sub.add_parser("import", help="import the spreadsheet")
    load.add_argument("path", help="path to the workbook, e.g. Finances_3.xlsx")
    load.add_argument(
        "--force",
        action="store_true",
        help="replace a document that already holds data",
    )
    load.add_argument(
        "--as-of",
        metavar="YYYY-MM-DD",
        help="the date the spreadsheet is current as of; defaults to today",
    )

    sub.add_parser("show", help="print the document as JSON")

    seed = sub.add_parser("seed", help="write a sample document for local work")
    seed.add_argument("--force", action="store_true", help="overwrite an existing local document")

    digest = sub.add_parser("digest", help="send the reminder digest")
    digest.add_argument(
        "--dry-run", action="store_true", help="print the digest instead of sending it"
    )
    digest.add_argument("--url", default="", help="link to the app, included in the email")

    sub.add_parser(
        "backup", help="copy the document to R2, encrypted, and verify the copy restores"
    )

    sub.add_parser(
        "selfcheck", help="check settings, secrets and storage as a job would, doing nothing"
    )

    args = parser.parse_args(argv)

    _configure_logging()
    # Before the app is imported: the instrumentation patches FastAPI.__init__.
    telemetry.configure(args.command)
    signal.signal(signal.SIGTERM, _terminate)

    try:
        if args.command == "serve":
            return _serve(args)
        if args.command == "import":
            return _import(args)
        if args.command == "show":
            return _show()
        if args.command == "seed":
            return _seed(args)
        if args.command == "digest":
            return _digest(args)
        if args.command == "backup":
            from . import backup

            return backup.run()
        if args.command == "selfcheck":
            from . import selfcheck

            return selfcheck.run()
    finally:
        telemetry.flush()

    return 1


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    uvicorn.run(
        "finances.api.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        # Access logs are noise against a tight shared ingestion cap.
        access_log=False,
    )
    return 0


def _import(args: argparse.Namespace) -> int:
    """Migrate the spreadsheet, printing every total beside the sheet's own.

    Refuses a document that holds anything: this replaces rather than merges.
    """
    from . import store
    from .importer import import_workbook

    as_of = date.fromisoformat(args.as_of) if args.as_of else date.today()
    existing, etag = store.load()
    populated = bool(existing.pots or existing.outgoings or existing.renewals)
    if populated and not args.force:
        logger.error(
            "refusing to import: the document already holds %d pot(s), %d outgoing(s) "
            "and %d renewal(s), and importing replaces rather than merges. "
            "Pass --force if that is what you want.",
            len(existing.pots),
            len(existing.outgoings),
            len(existing.renewals),
        )
        return 1

    result = import_workbook(args.path, today=as_of)

    print()
    print(f"{'':36} {'spreadsheet':>14} {'imported':>14}")
    failures = 0
    for check in result.checks:
        mark = " " if check.ok else "!"
        if not check.ok:
            failures += 1
        print(f"{mark} {check.label:34} {check.sheet:>14} {check.imported:>14}")
        if check.note:
            print(f"    {check.note}")
    print()
    for note in result.skipped:
        print(f"  not imported: {note}")
    print()

    if failures:
        logger.error("%d check(s) did not reconcile; nothing was written", failures)
        return 1

    store.save(result.document, etag)
    logger.info(
        "imported %d pot(s), %d outgoing(s), %d renewal(s), %d wealth account(s)",
        len(result.document.pots),
        len(result.document.outgoings),
        len(result.document.renewals),
        len(result.document.wealth_accounts),
    )
    return 0


def _seed(args: argparse.Namespace) -> int:
    """Write a sample document to the *local* file; refuses when STATE_CONTAINER_URL is set."""
    from . import store
    from .seed import sample_document

    if settings().state_container_url:
        logger.error(
            "refusing to seed: STATE_CONTAINER_URL is set, and this would overwrite "
            "the real document with invented figures. Run it without that variable."
        )
        return 1

    path = store.local_path()
    if path.exists() and not args.force:
        logger.error("refusing to seed: %s already exists. Pass --force to replace it.", path)
        return 1

    doc = sample_document()
    store.save(doc)
    logger.info("seeded %s — %d pot(s), %d renewal(s)", path, len(doc.pots), len(doc.renewals))
    return 0


def _digest(args: argparse.Namespace) -> int:
    from .digest import run

    # Always 0: a bad minute at Resend shouldn't raise a job-failure alert.
    run(dry_run=args.dry_run, app_url=args.url)
    return 0


def _show() -> int:
    from . import store

    doc, _etag = store.load()
    print(doc.to_json())
    return 0
