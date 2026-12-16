"""
FastAPI Webhook Receiver & Remediation API (Package 5.1).

Exposes:
- `POST /api/webhooks/sentry`: Receives real Sentry webhooks (`error.created`,
  `event_alert`, `issue.created`) with optional HMAC-SHA256 verification.
- `POST /api/remediation/run`: Direct synchronous trigger for testing raw Sentry payloads.
- `GET /api/remediation/runs`: Audit log of recent remediation executions.
- `GET /api/remediation/metrics`: Aggregated PoC latency, redaction, token, and cost metrics.

Can run standalone (`uvicorn remediation_agent.orchestrator.server:app --port 8001`)
or be mounted directly onto `dummy_app.main:app` for single-tunnel local testing.
"""

import json
import logging
from typing import Any

from fastapi import APIRouter, BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from remediation_agent.orchestrator.models import (
    OrchestratorMetricsSummary,
    RemediationRunRecord,
)
from remediation_agent.orchestrator.pipeline import AutoRemediationOrchestrator
from remediation_agent.orchestrator.webhook_parser import verify_sentry_signature

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)


class DirectRemediationRequest(BaseModel):
    """Payload for triggering the remediation pipeline directly without a Sentry webhook envelope."""

    event: dict[str, Any] = Field(description="Raw Sentry event JSON payload.")
    issue_id: str | None = Field(
        default=None,
        description="Optional explicit issue ID used for branch naming (`fix/sentry-issue-<id>`).",
    )
    dry_run: bool = Field(
        default=True,
        description="When True, validates patches and previews PR without mutating GitHub.",
    )
    force: bool = Field(
        default=False,
        description="Bypass in-memory duplicate issue deduplication.",
    )


def create_orchestrator_router(
    orchestrator: AutoRemediationOrchestrator | None = None,
) -> APIRouter:
    """Build an injectable FastAPI router wired to an `AutoRemediationOrchestrator` instance."""
    service = orchestrator or AutoRemediationOrchestrator()
    router = APIRouter(tags=["Auto-Remediation Orchestrator (Package 5)"])

    @router.post("/api/webhooks/sentry")
    async def ingest_sentry_webhook(
        request: Request,
        background_tasks: BackgroundTasks,
        dry_run: bool | None = Query(default=None),
        sync: bool = Query(default=False),
        force: bool = Query(default=False),
    ) -> JSONResponse:
        """
        Receive Sentry webhooks (`error.created`, `event_alert`, `issue.created`).

        By default (`sync=false`), acknowledges immediately with HTTP 202 and executes
        Sanitization -> Gemini -> GitHub PR delivery in a background task so Sentry
        webhooks never time out. Pass `?sync=true` for inline execution during local tests.
        """
        raw_body = await request.body()
        signature = request.headers.get("Sentry-Hook-Signature")

        if not verify_sentry_signature(
            raw_body=raw_body,
            signature_header=signature,
            webhook_secret=service.config.webhook_secret,
        ):
            raise HTTPException(
                status_code=401,
                detail="Invalid Sentry-Hook-Signature HMAC-SHA256 header.",
            )

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid JSON payload: {exc}") from exc

        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Webhook body must be a JSON object.")

        hook_resource = request.headers.get("Sentry-Hook-Resource")

        if sync:
            record = service.process_webhook_payload(
                payload=payload,
                hook_resource=hook_resource,
                dry_run=dry_run,
                force=force,
            )
            status_code = 500 if record.status == "failed" else 200
            return JSONResponse(status_code=status_code, content=record.model_dump())

        background_tasks.add_task(
            service.process_webhook_payload,
            payload=payload,
            hook_resource=hook_resource,
            dry_run=dry_run,
            force=force,
        )
        return JSONResponse(
            status_code=202,
            content={
                "status": "accepted",
                "message": "Sentry webhook accepted for asynchronous auto-remediation.",
                "hook_resource": hook_resource or "auto",
                "dry_run": service.config.default_dry_run if dry_run is None else dry_run,
            },
        )

    @router.post("/api/remediation/run", response_model=RemediationRunRecord)
    async def run_direct_remediation(body: DirectRemediationRequest) -> RemediationRunRecord:
        """Synchronously execute Sanitization -> Gemini -> GitHub PR on a raw Sentry event."""
        return service.process_webhook_payload(
            payload=body.event,
            hook_resource="raw_event",
            dry_run=body.dry_run,
            force=body.force,
            issue_id_override=body.issue_id,
        )

    @router.get("/api/remediation/runs")
    async def get_remediation_runs(limit: int = Query(default=25, ge=1, le=100)) -> dict[str, Any]:
        """Return recent auto-remediation execution records."""
        runs = service.list_runs(limit=limit)
        return {
            "count": len(runs),
            "runs": [r.model_dump() for r in runs],
        }

    @router.get("/api/remediation/metrics", response_model=OrchestratorMetricsSummary)
    async def get_remediation_metrics() -> OrchestratorMetricsSummary:
        """Return aggregated PoC latency, PII redaction, token usage, and cost metrics."""
        return service.get_metrics_summary()

    return router


def create_app(
    orchestrator: AutoRemediationOrchestrator | None = None,
) -> FastAPI:
    """Create the standalone FastAPI Orchestrator application."""
    standalone_app = FastAPI(
        title="Auto-Remediation Orchestrator (Sentry -> GitHub)",
        description=(
            "End-to-end PoC service (Package 5): Sentry Webhook Ingestion -> "
            "Deterministic US PII Sanitizer -> Gemini Agent -> GitHub Pull Request Delivery."
        ),
        version="0.1.0",
    )
    standalone_app.include_router(create_orchestrator_router(orchestrator))

    @standalone_app.get("/health")
    async def healthcheck() -> dict[str, str]:
        return {"status": "ok", "service": "remediation-orchestrator"}

    return standalone_app


default_orchestrator = AutoRemediationOrchestrator()
app = create_app(default_orchestrator)
