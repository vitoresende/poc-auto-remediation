"""
End-to-End Auto-Remediation Pipeline Orchestrator (Package 5.1 & 5.3).

Connects all PoC modules into a single traceable workflow:
  Sentry Ingestion -> Package 2 Deterministic PII Sanitizer -> Package 4 Gemini Agent
  & GitHub Context Retrieval -> Package 3 GitHub PR Delivery -> Metrics & Audit Log.
"""

import json
import re
import threading
import time
from typing import Any
import uuid

import httpx

from remediation_agent.agent import GeminiRemediationAgent
from remediation_agent.github import GitHubClient
from remediation_agent.orchestrator.models import (
    OrchestratorConfig,
    OrchestratorMetricsSummary,
    RemediationRunRecord,
    estimate_token_cost_usd,
)
from remediation_agent.orchestrator.webhook_parser import (
    fetch_latest_sentry_issue_event,
    normalize_sentry_webhook,
)
from remediation_agent.sanitizer import sanitize_sentry_event

RE_MASK_PLACEHOLDER = re.compile(r"\[MASKED_[A-Z0-9_]+\]")


def _count_breadcrumbs(event: dict[str, Any]) -> int:
    """Count breadcrumb entries in either dict-wrapped or list format."""
    crumbs = event.get("breadcrumbs")
    if isinstance(crumbs, dict) and isinstance(crumbs.get("values"), list):
        return len(crumbs["values"])
    if isinstance(crumbs, list):
        return len(crumbs)
    return 0


def _adapt_sentry_api_entries(event: dict[str, Any]) -> dict[str, Any]:
    """
    Adapt Sentry REST API event format (`entries: [{type, data}, ...]`) into standard
    top-level Sentry SDK keys (`exception`, `breadcrumbs`, `request`) when needed.
    """
    if "exception" in event or not isinstance(event.get("entries"), list):
        return event

    adapted = dict(event)
    for entry in event["entries"]:
        if not isinstance(entry, dict):
            continue
        entry_type = entry.get("type")
        entry_data = entry.get("data")
        if entry_type in ("exception", "breadcrumbs", "request") and isinstance(entry_data, dict):
            adapted.setdefault(entry_type, entry_data)
    return adapted


class AutoRemediationOrchestrator:
    """Thread-safe coordinator executing the full Sentry -> Sanitizer -> Gemini -> GitHub flow."""

    def __init__(
        self,
        config: OrchestratorConfig | None = None,
        github_client: GitHubClient | None = None,
        agent: GeminiRemediationAgent | None = None,
        sentry_http_client: httpx.Client | None = None,
    ) -> None:
        self.config = config or OrchestratorConfig()
        self._injected_github_client = github_client
        self._injected_agent = agent
        self._sentry_http_client = sentry_http_client
        self._lock = threading.RLock()
        self._processed_issues: set[str] = set()
        self._runs: list[RemediationRunRecord] = []

    def _record_run(self, record: RemediationRunRecord) -> RemediationRunRecord:
        with self._lock:
            self._runs.insert(0, record)
            if len(self._runs) > 100:
                self._runs.pop()
        return record

    def list_runs(self, limit: int = 50) -> list[RemediationRunRecord]:
        """Return most recent remediation execution records."""
        with self._lock:
            return list(self._runs[:limit])

    def reset_state(self) -> None:
        """Clear in-memory deduplication cache and run history (useful for tests)."""
        with self._lock:
            self._processed_issues.clear()
            self._runs.clear()

    def get_metrics_summary(self) -> OrchestratorMetricsSummary:
        """Compute aggregated PoC performance, redaction, token, and cost metrics (Package 5.3)."""
        with self._lock:
            runs = list(self._runs)

        total = len(runs)
        if total == 0:
            return OrchestratorMetricsSummary()

        completed = sum(1 for r in runs if r.status == "completed")
        dry_completed = sum(1 for r in runs if r.status == "dry_run_completed")
        skipped = sum(1 for r in runs if r.status in ("skipped_duplicate", "skipped_action"))
        failed = sum(1 for r in runs if r.status == "failed")

        executed = [r for r in runs if r.status in ("completed", "dry_run_completed")]
        attempted = len(executed) + failed
        success_rate = round((len(executed) / attempted) * 100.0, 2) if attempted > 0 else 0.0

        def _avg(values: list[float]) -> float:
            return round(sum(values) / len(values), 2) if values else 0.0

        return OrchestratorMetricsSummary(
            total_runs=total,
            completed_runs=completed,
            dry_run_completed_runs=dry_completed,
            skipped_runs=skipped,
            failed_runs=failed,
            success_rate_pct=success_rate,
            total_pii_masks_applied=sum(r.pii_masks_applied for r in runs),
            avg_sanitization_ms=_avg([r.sanitization_ms for r in executed]),
            avg_agent_ms=_avg([r.agent_ms for r in executed]),
            avg_delivery_ms=_avg([r.delivery_ms for r in executed]),
            avg_total_ms=_avg([r.total_ms for r in executed]),
            total_prompt_tokens=sum(r.token_usage.prompt_tokens for r in runs),
            total_candidates_tokens=sum(r.token_usage.candidates_tokens for r in runs),
            total_tokens=sum(r.token_usage.total_tokens for r in runs),
            total_estimated_cost_usd=round(sum(r.estimated_cost_usd for r in runs), 6),
        )

    def process_webhook_payload(
        self,
        payload: dict[str, Any],
        *,
        hook_resource: str | None = None,
        dry_run: bool | None = None,
        force: bool = False,
        issue_id_override: str | None = None,
    ) -> RemediationRunRecord:
        """
        Execute the full end-to-end remediation workflow for an incoming Sentry webhook
        or raw Sentry event payload.
        """
        run_id = uuid.uuid4().hex[:12]
        total_start = time.perf_counter()
        effective_dry_run = self.config.default_dry_run if dry_run is None else dry_run

        try:
            normalized = normalize_sentry_webhook(payload, hook_resource=hook_resource)
        except Exception as exc:
            return self._record_run(
                RemediationRunRecord(
                    run_id=run_id,
                    issue_id=issue_id_override or "unknown",
                    resource=hook_resource or "unknown",
                    status="failed",
                    dry_run=effective_dry_run,
                    total_ms=round((time.perf_counter() - total_start) * 1000.0, 2),
                    error_message=str(exc),
                )
            )

        issue_id = issue_id_override or normalized.issue_id

        if not normalized.should_process:
            return self._record_run(
                RemediationRunRecord(
                    run_id=run_id,
                    issue_id=issue_id,
                    sentry_issue_url=normalized.sentry_issue_url,
                    resource=normalized.resource,
                    status="skipped_action",
                    dry_run=effective_dry_run,
                    total_ms=round((time.perf_counter() - total_start) * 1000.0, 2),
                    error_message=normalized.skip_reason,
                )
            )

        # Deduplication guard to prevent duplicate branches/PRs on rapid error bursts
        with self._lock:
            is_duplicate = not force and issue_id in self._processed_issues
        if is_duplicate:
            return self._record_run(
                RemediationRunRecord(
                    run_id=run_id,
                    issue_id=issue_id,
                    sentry_issue_url=normalized.sentry_issue_url,
                    resource=normalized.resource,
                    status="skipped_duplicate",
                    dry_run=effective_dry_run,
                    total_ms=round((time.perf_counter() - total_start) * 1000.0, 2),
                    error_message=f"Issue '{issue_id}' has already been remediated in this session.",
                )
            )

        sanitization_ms = 0.0
        agent_ms = 0.0
        delivery_ms = 0.0
        pii_masks_applied = 0
        breadcrumbs_before = 0
        breadcrumbs_after = 0

        try:
            raw_event = normalized.event_payload
            if raw_event is None:
                raw_event = fetch_latest_sentry_issue_event(
                    issue_id=issue_id,
                    config=self.config,
                    http_client=self._sentry_http_client,
                )
            raw_event = _adapt_sentry_api_entries(raw_event)

            # Stage 1: Package 2 — Deterministic PII Sanitization (No-LLM)
            breadcrumbs_before = _count_breadcrumbs(raw_event)
            t_san = time.perf_counter()
            sanitized_event = sanitize_sentry_event(
                raw_event,
                max_breadcrumbs=self.config.max_breadcrumbs,
            )
            sanitization_ms = round((time.perf_counter() - t_san) * 1000.0, 2)
            breadcrumbs_after = _count_breadcrumbs(sanitized_event)
            pii_masks_applied = len(
                RE_MASK_PLACEHOLDER.findall(json.dumps(sanitized_event, ensure_ascii=False))
            )

            # Stage 2 & 3: Package 4 (Gemini + Context Retrieval) -> Package 3 (GitHub PR)
            gh_client = self._injected_github_client or GitHubClient()
            owns_gh = self._injected_github_client is None
            agent = self._injected_agent or GeminiRemediationAgent()

            try:
                t_agent = time.perf_counter()
                output = agent.resolve_event(
                    sentry_event=sanitized_event,
                    github_client=gh_client,
                    issue_id=issue_id,
                )
                agent_ms = round((time.perf_counter() - t_agent) * 1000.0, 2)

                pr_request = agent.to_pull_request_request(
                    output=output,
                    sentry_issue_url=normalized.sentry_issue_url,
                    draft=self.config.open_draft_prs,
                )

                t_delivery = time.perf_counter()
                pr_result = gh_client.deliver_remediation_pr(
                    pr_request=pr_request,
                    dry_run=effective_dry_run,
                )
                delivery_ms = round((time.perf_counter() - t_delivery) * 1000.0, 2)
            finally:
                if owns_gh:
                    gh_client.close()

            if not effective_dry_run:
                with self._lock:
                    self._processed_issues.add(issue_id)

            total_ms = round((time.perf_counter() - total_start) * 1000.0, 2)
            record = RemediationRunRecord(
                run_id=run_id,
                issue_id=issue_id,
                sentry_issue_url=normalized.sentry_issue_url,
                resource=normalized.resource,
                status="dry_run_completed" if effective_dry_run else "completed",
                dry_run=effective_dry_run,
                model=output.model,
                exception_type=output.exception_type,
                exception_value=output.exception_value,
                confidence=output.plan.confidence,
                branch_name=pr_result.branch_name,
                pr_number=pr_result.pr_number,
                pr_url=pr_result.pr_url,
                pr_title=pr_result.pr_title,
                committed_files=pr_result.committed_files,
                pii_masks_applied=pii_masks_applied,
                breadcrumbs_before=breadcrumbs_before,
                breadcrumbs_after=breadcrumbs_after,
                sanitization_ms=sanitization_ms,
                agent_ms=agent_ms,
                delivery_ms=delivery_ms,
                total_ms=total_ms,
                token_usage=output.token_usage,
                estimated_cost_usd=estimate_token_cost_usd(output.token_usage),
            )
            return self._record_run(record)

        except Exception as exc:
            total_ms = round((time.perf_counter() - total_start) * 1000.0, 2)
            return self._record_run(
                RemediationRunRecord(
                    run_id=run_id,
                    issue_id=issue_id,
                    sentry_issue_url=normalized.sentry_issue_url,
                    resource=normalized.resource,
                    status="failed",
                    dry_run=effective_dry_run,
                    pii_masks_applied=pii_masks_applied,
                    breadcrumbs_before=breadcrumbs_before,
                    breadcrumbs_after=breadcrumbs_after,
                    sanitization_ms=sanitization_ms,
                    agent_ms=agent_ms,
                    delivery_ms=delivery_ms,
                    total_ms=total_ms,
                    error_message=str(exc),
                )
            )
