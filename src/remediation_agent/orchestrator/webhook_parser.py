"""
Sentry Webhook Signature Verification & Payload Normalization (Package 5.1).

Supports:
1. Sentry Internal Integration `error.created` webhooks (`Sentry-Hook-Resource: error`).
2. Sentry Issue Alert `event_alert` webhooks (`Sentry-Hook-Resource: event_alert`).
3. Sentry `issue.created` webhooks (`Sentry-Hook-Resource: issue`), with optional
   latest-event retrieval via the Sentry REST API when `SENTRY_AUTH_TOKEN` is configured.
4. Direct raw Sentry Event JSON payloads (e.g., `fixtures/sentry_*.json`) for offline testing.
"""

import hashlib
import hmac
from typing import Any

import httpx

from remediation_agent.orchestrator.models import (
    NormalizedSentryWebhook,
    OrchestratorConfig,
    OrchestratorError,
)


def verify_sentry_signature(
    raw_body: bytes,
    signature_header: str | None,
    webhook_secret: str,
) -> bool:
    """
    Verify Sentry's `Sentry-Hook-Signature` HMAC-SHA256 header.

    If `webhook_secret` is empty (sandbox/local testing without secret), returns `True`.
    """
    if not webhook_secret:
        return True
    if not signature_header:
        return False

    expected = hmac.new(
        key=webhook_secret.encode("utf-8"),
        msg=raw_body,
        digestmod=hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header.strip())


def fetch_latest_sentry_issue_event(
    issue_id: str,
    config: OrchestratorConfig,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """
    Fetch the latest full event JSON (with stack trace and breadcrumbs) for a Sentry issue
    via `GET /api/0/issues/{issue_id}/events/latest/`.
    """
    if not config.sentry_auth_token:
        raise OrchestratorError(
            f"Sentry `issue.created` webhook for issue '{issue_id}' does not embed stacktrace "
            "frames. Either enable `error` webhooks in your Sentry Internal Integration or set "
            "`SENTRY_AUTH_TOKEN` in `.env` so the orchestrator can fetch the latest event."
        )

    url = f"{config.sentry_api_base_url}/issues/{issue_id}/events/latest/"
    headers = {
        "Authorization": f"Bearer {config.sentry_auth_token}",
        "Accept": "application/json",
    }

    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0, follow_redirects=True)
    try:
        response = client.get(url, headers=headers)
        if response.status_code >= 400:
            raise OrchestratorError(
                f"Failed to fetch latest Sentry event for issue '{issue_id}' "
                f"(HTTP {response.status_code}): {response.text}"
            )
        return response.json()
    except httpx.HTTPError as exc:
        raise OrchestratorError(
            f"Network error fetching latest Sentry event for issue '{issue_id}': {exc}"
        ) from exc
    finally:
        if owns_client:
            client.close()


def normalize_sentry_webhook(
    payload: dict[str, Any],
    hook_resource: str | None = None,
) -> NormalizedSentryWebhook:
    """
    Parse incoming Sentry webhook envelopes (`error`, `event_alert`, `issue`) or direct
    raw Sentry event dictionaries into a unified `NormalizedSentryWebhook`.
    """
    resource = (hook_resource or "").strip().lower()
    action = str(payload.get("action") or "").strip().lower()
    data = payload.get("data")

    # Case 1: Sentry `error.created` webhook
    if resource == "error" or (isinstance(data, dict) and isinstance(data.get("error"), dict)):
        if action and action != "created":
            issue_id = str((data or {}).get("error", {}).get("issue_id") or "unknown")
            return NormalizedSentryWebhook(
                resource="error",
                action=action,
                issue_id=issue_id,
                should_process=False,
                skip_reason=f"Ignoring Sentry error webhook action '{action}' (only 'created' is remediated).",
            )
        error_obj = (data or {}).get("error") or {}
        issue_id = str(
            error_obj.get("issue_id")
            or error_obj.get("group_id")
            or error_obj.get("event_id")
            or "unknown"
        )
        return NormalizedSentryWebhook(
            resource="error",
            action=action or "created",
            issue_id=issue_id,
            sentry_issue_url=error_obj.get("web_url") or error_obj.get("url"),
            event_payload=error_obj,
        )

    # Case 2: Sentry Issue Alert `event_alert` webhook
    if resource == "event_alert" or (isinstance(data, dict) and isinstance(data.get("event"), dict)):
        if action and action != "triggered":
            event_obj = (data or {}).get("event") or {}
            return NormalizedSentryWebhook(
                resource="event_alert",
                action=action,
                issue_id=str(event_obj.get("issue_id") or event_obj.get("event_id") or "unknown"),
                should_process=False,
                skip_reason=f"Ignoring Sentry event_alert action '{action}' (only 'triggered' is remediated).",
            )
        event_obj = (data or {}).get("event") or {}
        issue_id = str(
            event_obj.get("issue_id")
            or event_obj.get("group_id")
            or event_obj.get("event_id")
            or "unknown"
        )
        return NormalizedSentryWebhook(
            resource="event_alert",
            action=action or "triggered",
            issue_id=issue_id,
            sentry_issue_url=event_obj.get("web_url") or event_obj.get("url"),
            event_payload=event_obj,
        )

    # Case 3: Sentry `issue.created` webhook (metadata only; requires fetching latest event)
    if resource == "issue" or (isinstance(data, dict) and isinstance(data.get("issue"), dict)):
        issue_obj = (data or {}).get("issue") or {}
        issue_id = str(issue_obj.get("id") or issue_obj.get("shortId") or "unknown")
        if action and action != "created":
            return NormalizedSentryWebhook(
                resource="issue",
                action=action,
                issue_id=issue_id,
                sentry_issue_url=issue_obj.get("permalink"),
                should_process=False,
                skip_reason=f"Ignoring Sentry issue webhook action '{action}' (only 'created' is remediated).",
            )
        embedded_event = issue_obj.get("event") if isinstance(issue_obj.get("event"), dict) else None
        return NormalizedSentryWebhook(
            resource="issue",
            action=action or "created",
            issue_id=issue_id,
            sentry_issue_url=issue_obj.get("permalink"),
            event_payload=embedded_event,
        )

    # Case 4: Direct raw Sentry event JSON (e.g., fixtures/sentry_*.json)
    if "exception" in payload or "event_id" in payload:
        tags = payload.get("tags") if isinstance(payload.get("tags"), dict) else {}
        issue_id = str(
            payload.get("issue_id")
            or tags.get("scenario_slug")
            or payload.get("event_id")
            or "raw-event"
        )
        return NormalizedSentryWebhook(
            resource="raw_event",
            action="direct",
            issue_id=issue_id,
            sentry_issue_url=payload.get("web_url") or payload.get("url"),
            event_payload=payload,
        )

    raise OrchestratorError(
        "Unrecognized Sentry payload format: expected 'error', 'event_alert', 'issue', or raw Sentry event JSON."
    )
