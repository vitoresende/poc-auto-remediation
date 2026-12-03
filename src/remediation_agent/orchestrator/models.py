"""Data models, metrics records, and configuration for the Package 5 Orchestrator."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from remediation_agent.agent.models import TokenUsage

BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent
load_dotenv(BASE_DIR / ".env")

# Reference pricing estimate (USD per 1M tokens) for Gemini Flash tier metrics reporting
DEFAULT_INPUT_COST_PER_1M_USD = 0.15
DEFAULT_OUTPUT_COST_PER_1M_USD = 0.60


class OrchestratorError(RuntimeError):
    """Raised when webhook ingestion or end-to-end pipeline orchestration fails."""


@dataclass
class OrchestratorConfig:
    """Runtime configuration for the Sentry -> GitHub Auto-Remediation Orchestrator."""

    webhook_secret: str = field(
        default_factory=lambda: os.environ.get("SENTRY_WEBHOOK_SECRET", "").strip()
    )
    sentry_auth_token: str = field(
        default_factory=lambda: os.environ.get("SENTRY_AUTH_TOKEN", "").strip()
    )
    sentry_api_base_url: str = field(
        default_factory=lambda: os.environ.get(
            "SENTRY_API_BASE_URL", "https://sentry.io/api/0"
        ).rstrip("/")
    )
    default_dry_run: bool = field(
        default_factory=lambda: os.environ.get("REMEDIATION_DRY_RUN", "false").lower()
        in ("1", "true", "yes")
    )
    open_draft_prs: bool = field(
        default_factory=lambda: os.environ.get("REMEDIATION_DRAFT_PR", "false").lower()
        in ("1", "true", "yes")
    )
    max_breadcrumbs: int = 10


class NormalizedSentryWebhook(BaseModel):
    """Unified representation extracted from Sentry webhooks or direct event payloads."""

    resource: str = Field(description="Sentry hook resource (error, event_alert, issue, raw_event).")
    action: str = Field(description="Webhook action (created, triggered, direct, etc.).")
    issue_id: str = Field(description="Unique Sentry issue identifier used for deduplication and branch naming.")
    sentry_issue_url: str | None = None
    event_payload: dict | None = Field(
        default=None,
        description="Full Sentry event dictionary containing exception stacktrace, vars, and breadcrumbs.",
    )
    should_process: bool = True
    skip_reason: str | None = None


class RemediationRunRecord(BaseModel):
    """Audit and observability record for a single end-to-end remediation execution."""

    run_id: str
    timestamp_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    issue_id: str
    sentry_issue_url: str | None = None
    resource: str = "raw_event"
    status: Literal[
        "completed",
        "dry_run_completed",
        "skipped_duplicate",
        "skipped_action",
        "failed",
    ]
    dry_run: bool = False
    model: str | None = None
    exception_type: str | None = None
    exception_value: str | None = None
    confidence: str | None = None
    branch_name: str | None = None
    pr_number: int | None = None
    pr_url: str | None = None
    pr_title: str | None = None
    committed_files: list[str] = Field(default_factory=list)
    pii_masks_applied: int = 0
    breadcrumbs_before: int = 0
    breadcrumbs_after: int = 0
    sanitization_ms: float = 0.0
    agent_ms: float = 0.0
    delivery_ms: float = 0.0
    total_ms: float = 0.0
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    estimated_cost_usd: float = 0.0
    error_message: str | None = None


class OrchestratorMetricsSummary(BaseModel):
    """Aggregated PoC operational metrics (Package 5.3)."""

    total_runs: int = 0
    completed_runs: int = 0
    dry_run_completed_runs: int = 0
    skipped_runs: int = 0
    failed_runs: int = 0
    success_rate_pct: float = 0.0
    total_pii_masks_applied: int = 0
    avg_sanitization_ms: float = 0.0
    avg_agent_ms: float = 0.0
    avg_delivery_ms: float = 0.0
    avg_total_ms: float = 0.0
    total_prompt_tokens: int = 0
    total_candidates_tokens: int = 0
    total_tokens: int = 0
    total_estimated_cost_usd: float = 0.0


def estimate_token_cost_usd(
    token_usage: TokenUsage,
    input_cost_per_1m: float = DEFAULT_INPUT_COST_PER_1M_USD,
    output_cost_per_1m: float = DEFAULT_OUTPUT_COST_PER_1M_USD,
) -> float:
    """Estimate USD cost for a Gemini remediation call from prompt and output token counts."""
    input_cost = (token_usage.prompt_tokens / 1_000_000.0) * input_cost_per_1m
    output_cost = (token_usage.candidates_tokens / 1_000_000.0) * output_cost_per_1m
    return round(input_cost + output_cost, 6)
