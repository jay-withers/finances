"""The reminder email, via Resend. Sending never raises: the log line is the output."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from .settings import optional_secret, secret, settings

logger = logging.getLogger(__name__)

RESEND_ENDPOINT = "https://api.resend.com/emails"
TIMEOUT_SECONDS = 20.0


@dataclass(frozen=True)
class MailResult:
    """The outcome of one send."""

    status: str
    provider_id: str | None = None
    error: str | None = None


def send(subject: str, html: str, text: str, client: Any = None) -> MailResult:
    """Send the digest, returning what happened; `skipped` when no recipient is configured."""
    # From Secret Manager: a personal address stays out of the repo, and needs no redeploy.
    recipient = optional_secret("DIGEST-EMAIL-TO")
    if not recipient:
        logger.info("no DIGEST-EMAIL-TO configured, not sending")
        return MailResult(status="skipped")

    recipients = [address.strip() for address in recipient.split(",") if address.strip()]

    try:
        import httpx

        payload = {
            "from": settings().digest_email_from,
            "to": recipients,
            "subject": subject,
            "html": html,
            "text": text,
        }
        headers = {
            "Authorization": f"Bearer {secret('RESEND-API-KEY')}",
            "Content-Type": "application/json",
        }
        if client is None:
            response = httpx.post(
                RESEND_ENDPOINT, json=payload, headers=headers, timeout=TIMEOUT_SECONDS
            )
        else:
            response = client.post(RESEND_ENDPOINT, json=payload, headers=headers)
        response.raise_for_status()
        body = response.json()
    except Exception as exc:
        # Not raised: the digest is already composed and logged.
        logger.warning("digest email failed: %s", exc)
        return MailResult(status="failed", error=str(exc))

    provider_id = body.get("id") if isinstance(body, dict) else None
    logger.info("digest emailed to %d recipient(s), id %s", len(recipients), provider_id)
    return MailResult(status="sent", provider_id=provider_id)
