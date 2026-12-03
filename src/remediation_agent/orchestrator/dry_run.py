"""
Integrated End-to-End Dry Run & Metrics CLI (Package 5.2 & 5.3).

Usage:
  # Dry run against a single fixture (default: no GitHub mutations)
  poetry run python -m remediation_agent.orchestrator.dry_run \
    --fixture fixtures/sentry_discount_none_bug.json

  # Dry run against all 4 fixtures and print a Markdown metrics report
  poetry run python -m remediation_agent.orchestrator.dry_run --all

  # Live run opening a real Pull Request on GitHub
  poetry run python -m remediation_agent.orchestrator.dry_run \
    --fixture fixtures/sentry_discount_none_bug.json --live --issue-id SENTRY-LIVE-1
"""

import argparse
import json
from pathlib import Path

from remediation_agent.orchestrator.models import (
    OrchestratorMetricsSummary,
    RemediationRunRecord,
)
from remediation_agent.orchestrator.pipeline import AutoRemediationOrchestrator

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
DEFAULT_FIXTURES_DIR = REPO_ROOT / "fixtures"


def format_metrics_markdown(
    records: list[RemediationRunRecord],
    summary: OrchestratorMetricsSummary,
) -> str:
    """Format run results and aggregated metrics into a clean Markdown report."""
    lines = [
        "# PoC Auto-Remediation Integrated Run Report",
        "",
        "| Issue ID | Status | Exception | PII Masks | Crumbs | Sanitize (ms) | Agent (ms) | Total (ms) | Tokens | Est. Cost (USD) | Branch / PR |",
        "| :--- | :--- | :--- | ---: | :--- | ---: | ---: | ---: | ---: | ---: | :--- |",
    ]
    for r in records:
        pr_col = r.pr_url or r.branch_name or r.error_message or "-"
        lines.append(
            f"| `{r.issue_id}` | `{r.status}` | `{r.exception_type or '-'}` | "
            f"{r.pii_masks_applied} | {r.breadcrumbs_before}->{r.breadcrumbs_after} | "
            f"{r.sanitization_ms:.1f} | {r.agent_ms:.1f} | {r.total_ms:.1f} | "
            f"{r.token_usage.total_tokens} | ${r.estimated_cost_usd:.6f} | {pr_col} |"
        )

    lines.extend(
        [
            "",
            "## Aggregated Summary",
            f"- **Total Runs:** {summary.total_runs} (Success Rate: {summary.success_rate_pct:.1f}%)",
            f"- **Total PII Masks Applied:** {summary.total_pii_masks_applied}",
            f"- **Average Sanitization Latency:** {summary.avg_sanitization_ms:.2f} ms",
            f"- **Average Gemini + Context Latency:** {summary.avg_agent_ms:.2f} ms",
            f"- **Average Total Latency:** {summary.avg_total_ms:.2f} ms",
            f"- **Total Tokens:** {summary.total_tokens} "
            f"({summary.total_prompt_tokens} prompt + {summary.total_candidates_tokens} output)",
            f"- **Estimated Gemini Cost:** ${summary.total_estimated_cost_usd:.6f} USD",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run end-to-end Sentry -> Sanitizer -> Gemini -> GitHub PoC evaluation."
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        help="Path to a single Sentry JSON fixture file.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Run against all canonical `fixtures/sentry_*.json` files.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Disable dry-run mode and actually create branches + Pull Requests on GitHub.",
    )
    parser.add_argument(
        "--issue-id",
        type=str,
        default=None,
        help="Optional explicit Sentry issue ID override (only for single `--fixture` runs).",
    )
    parser.add_argument(
        "--report-out",
        type=Path,
        default=None,
        help="Optional file path to save the Markdown report.",
    )

    args = parser.parse_args()
    fixture_paths: list[Path] = []

    if args.all:
        fixture_paths = sorted(DEFAULT_FIXTURES_DIR.glob("sentry_*.json"))
    elif args.fixture:
        fixture_paths = [args.fixture]
    else:
        fixture_paths = [DEFAULT_FIXTURES_DIR / "sentry_discount_none_bug.json"]

    orchestrator = AutoRemediationOrchestrator()
    dry_run = not args.live
    records: list[RemediationRunRecord] = []

    for idx, fixture_path in enumerate(fixture_paths, start=1):
        raw_event = json.loads(fixture_path.read_text(encoding="utf-8"))
        issue_id = args.issue_id if (args.issue_id and len(fixture_paths) == 1) else (
            f"poc-{idx}-{fixture_path.stem.replace('sentry_', '')}"
        )
        print(f"[{idx}/{len(fixture_paths)}] Processing {fixture_path.name} (dry_run={dry_run})...")
        record = orchestrator.process_webhook_payload(
            payload=raw_event,
            hook_resource="raw_event",
            dry_run=dry_run,
            force=True,
            issue_id_override=issue_id,
        )
        records.append(record)

    report = format_metrics_markdown(records, orchestrator.get_metrics_summary())
    print("\n" + report)

    if args.report_out:
        args.report_out.write_text(report + "\n", encoding="utf-8")
        print(f"\nReport saved to {args.report_out}")


if __name__ == "__main__":
    main()
