"""
End-to-End Test Suite for Package 5 (Webhook Receiver, Orchestrator & Metrics).

Tests the full Sentry -> Sanitizer -> Gemini -> GitHub PR pipeline offline using
mocked HTTP transports and a fake `google-genai` client.
"""

import base64
import hashlib
import hmac
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
import httpx

from dummy_app.config import settings
from remediation_agent.agent import (
    AgentConfig,
    CodePatch,
    GeminiRemediationAgent,
    RemediationPlan,
    UnitTestFile,
)
from remediation_agent.github import GitHubClient, GitHubConfig
from remediation_agent.orchestrator import (
    AutoRemediationOrchestrator,
    OrchestratorConfig,
    normalize_sentry_webhook,
    verify_sentry_signature,
)
from remediation_agent.orchestrator.dry_run import format_metrics_markdown
from remediation_agent.orchestrator.pipeline import _adapt_sentry_api_entries
from remediation_agent.orchestrator.server import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_mock_github_delivery_client() -> GitHubClient:
    """Mock GitHub REST API supporting both reading local repo files and creating branches/PRs."""

    def handler(request: httpx.Request) -> httpx.Response:
        prefix = "/repos/vitoresende/poc-auto-remediation"

        if request.method == "GET" and request.url.path.startswith(f"{prefix}/contents/"):
            rel_path = request.url.path[len(f"{prefix}/contents/") :]
            local_file = REPO_ROOT / rel_path
            if not local_file.exists():
                return httpx.Response(404, json={"message": "Not Found"})
            encoded = base64.b64encode(local_file.read_bytes()).decode("ascii")
            return httpx.Response(
                200,
                json={"sha": f"sha_{rel_path}", "encoding": "base64", "content": encoded},
            )

        if request.method == "GET" and request.url.path == f"{prefix}/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": "main_head_sha_abc"}})

        if request.method == "POST" and request.url.path == f"{prefix}/git/refs":
            return httpx.Response(201, json={"ref": "refs/heads/fix/sentry-issue-test"})

        if request.method == "PUT" and request.url.path.startswith(f"{prefix}/contents/"):
            return httpx.Response(200, json={"commit": {"sha": "commit_sha_xyz"}})

        if request.method == "POST" and request.url.path == f"{prefix}/pulls":
            return httpx.Response(
                201,
                json={
                    "number": 42,
                    "html_url": "https://github.com/vitoresende/poc-auto-remediation/pull/42",
                },
            )

        return httpx.Response(500, json={"message": f"Unexpected call: {request.method} {request.url}"})

    cfg = GitHubConfig(
        token="github_pat_mock_token",
        repository="vitoresende/poc-auto-remediation",
        base_branch="main",
    )
    mock_http = httpx.Client(base_url=cfg.api_base_url, transport=httpx.MockTransport(handler))
    return GitHubClient(config=cfg, http_client=mock_http)


def _make_fake_gemini_agent() -> GeminiRemediationAgent:
    """Return a `GeminiRemediationAgent` backed by a deterministic fake Gemini SDK response."""
    mock_plan = RemediationPlan(
        pr_title="fix(checkout): safely handle None promotional discount",
        rca_summary="Default missing or None `discount` dictionary before reading `percentage`.",
        confidence="high",
        patches=[
            CodePatch(
                path="src/dummy_app/services/checkout_service.py",
                original_snippet=(
                    '    discount_block = order_payload["discount"]\n\n'
                    "    # BUG: discount_block can be None when no coupon is applied by the user\n"
                    '    discount_percentage = float(discount_block["percentage"])'
                ),
                replacement_snippet=(
                    '    discount_block = order_payload.get("discount") or {}\n'
                    '    discount_percentage = float(discount_block.get("percentage", 0.0))'
                ),
                commit_message="fix(checkout): handle None discount safely",
            )
        ],
        unit_test=UnitTestFile(
            path="tests/test_remediation_orchestrator_demo.py",
            content=(
                "from dummy_app.services.checkout_service import apply_promotional_discount\n\n\n"
                "def test_none_discount_safe() -> None:\n"
                '    res = apply_promotional_discount({"subtotal": 50.0, "discount": None})\n'
                '    assert res["final_total"] == 50.0\n'
            ),
            commit_message="test(checkout): add regression test for None discount",
        ),
    )

    class _FakeModels:
        def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
            del model, contents, config
            return SimpleNamespace(
                text=mock_plan.model_dump_json(),
                parsed=mock_plan,
                usage_metadata=SimpleNamespace(
                    prompt_token_count=1100,
                    candidates_token_count=290,
                    total_token_count=1390,
                ),
            )

    return GeminiRemediationAgent(
        config=AgentConfig(api_key="fake-key", model="gemini-3-flash-preview"),
        genai_client=SimpleNamespace(models=_FakeModels()),
    )


def test_verify_sentry_hmac_signature() -> None:
    secret = "whsec_test_secret_123"
    body = b'{"action":"created","data":{"error":{"issue_id":"99"}}}'
    valid_sig = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()

    assert verify_sentry_signature(body, valid_sig, secret) is True
    assert verify_sentry_signature(body, "deadbeef", secret) is False
    assert verify_sentry_signature(body, None, secret) is False
    assert verify_sentry_signature(body, None, "") is True


def test_normalize_sentry_webhook_envelopes() -> None:
    error_hook = normalize_sentry_webhook(
        {
            "action": "created",
            "data": {
                "error": {
                    "issue_id": "555123",
                    "web_url": "https://sentry.io/issues/555123/",
                    "exception": {"values": []},
                }
            },
        },
        hook_resource="error",
    )
    assert error_hook.should_process is True
    assert error_hook.issue_id == "555123"
    assert error_hook.sentry_issue_url == "https://sentry.io/issues/555123/"

    resolved_issue = normalize_sentry_webhook(
        {"action": "resolved", "data": {"issue": {"id": "555123"}}},
        hook_resource="issue",
    )
    assert resolved_issue.should_process is False

    alert_hook = normalize_sentry_webhook(
        {
            "action": "triggered",
            "data": {"event": {"issue_id": "777", "exception": {"values": []}}},
        },
        hook_resource="event_alert",
    )
    assert alert_hook.should_process is True
    assert alert_hook.issue_id == "777"


def test_orchestrator_end_to_end_pipeline_deduplication_and_metrics() -> None:
    raw_event = json.loads(
        (settings.fixtures_dir / "sentry_discount_none_bug.json").read_text(encoding="utf-8")
    )
    webhook_payload = {
        "action": "created",
        "data": {
            "error": {
                **raw_event,
                "issue_id": "SENTRY-7001",
                "web_url": "https://sentry.io/organizations/demo/issues/7001/",
            }
        },
    }

    orchestrator = AutoRemediationOrchestrator(
        config=OrchestratorConfig(default_dry_run=False),
        github_client=_make_mock_github_delivery_client(),
        agent=_make_fake_gemini_agent(),
    )

    # First run creates PR #42
    record = orchestrator.process_webhook_payload(webhook_payload, hook_resource="error")
    assert record.status == "completed"
    assert record.pr_number == 42
    assert record.pr_url == "https://github.com/vitoresende/poc-auto-remediation/pull/42"
    assert record.branch_name == "fix/sentry-issue-sentry-7001"
    assert record.pii_masks_applied > 0
    assert record.token_usage.total_tokens == 1390
    assert record.estimated_cost_usd > 0

    # Second identical issue_id is deduplicated
    duplicate = orchestrator.process_webhook_payload(webhook_payload, hook_resource="error")
    assert duplicate.status == "skipped_duplicate"

    # Metrics summary & Markdown report
    metrics = orchestrator.get_metrics_summary()
    assert metrics.total_runs == 2
    assert metrics.completed_runs == 1
    assert metrics.skipped_runs == 1
    assert metrics.success_rate_pct == 100.0
    assert metrics.total_tokens == 1390

    markdown = format_metrics_markdown([record, duplicate], metrics)
    assert "SENTRY-7001" in markdown
    assert "Success Rate: 100.0%" in markdown


def test_orchestrator_fetches_latest_event_for_issue_created_webhook() -> None:
    raw_event = json.loads(
        (settings.fixtures_dir / "sentry_discount_none_bug.json").read_text(encoding="utf-8")
    )
    # Simulate Sentry REST API `entries[]` response format
    sentry_api_event = {
        "eventID": raw_event["event_id"],
        "user": raw_event["user"],
        "tags": raw_event["tags"],
        "entries": [
            {"type": "exception", "data": raw_event["exception"]},
            {"type": "breadcrumbs", "data": raw_event["breadcrumbs"]},
        ],
    }

    def sentry_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/0/issues/8888/events/latest/"
        assert request.headers["Authorization"] == "Bearer sntrys_mock_token"
        return httpx.Response(200, json=sentry_api_event)

    sentry_http = httpx.Client(transport=httpx.MockTransport(sentry_handler))
    orchestrator = AutoRemediationOrchestrator(
        config=OrchestratorConfig(sentry_auth_token="sntrys_mock_token"),
        github_client=_make_mock_github_delivery_client(),
        agent=_make_fake_gemini_agent(),
        sentry_http_client=sentry_http,
    )

    record = orchestrator.process_webhook_payload(
        {
            "action": "created",
            "data": {
                "issue": {
                    "id": "8888",
                    "permalink": "https://sentry.io/organizations/demo/issues/8888/",
                }
            },
        },
        hook_resource="issue",
        dry_run=True,
    )
    assert record.status == "dry_run_completed"
    assert record.issue_id == "8888"
    assert record.branch_name == "fix/sentry-issue-8888"


def test_adapt_sentry_api_entries_normalizes_camelcase_frames_and_context() -> None:
    """Ensure Sentry REST API `entries[]` camelCase frame keys normalize to SDK snake_case."""
    sentry_api_event = {
        "eventID": "evt_camel_123",
        "entries": [
            {
                "type": "exception",
                "data": {
                    "values": [
                        {
                            "type": "AttributeError",
                            "value": "'NoneType' object has no attribute 'strip'",
                            "stacktrace": {
                                "frames": [
                                    {
                                        "filename": "dummy_app/services/auth_billing_service.py",
                                        "absPath": "/app/src/dummy_app/services/auth_billing_service.py",
                                        "function": "_extract_primary_transaction",
                                        "lineNo": 109,
                                        "colNo": 12,
                                        "inApp": True,
                                        "context": [
                                            [108, "    primary_txn = batch.get('primary_transaction')"],
                                            [109, "    return primary_txn.strip()"],
                                            [110, ""],
                                        ],
                                    }
                                ]
                            },
                        }
                    ]
                },
            }
        ],
    }

    adapted = _adapt_sentry_api_entries(sentry_api_event)
    assert "entries" not in adapted
    frame = adapted["exception"]["values"][0]["stacktrace"]["frames"][0]
    assert frame["lineno"] == 109
    assert frame["colno"] == 12
    assert frame["in_app"] is True
    assert frame["abs_path"] == "/app/src/dummy_app/services/auth_billing_service.py"
    assert frame["context_line"] == "    return primary_txn.strip()"
    assert frame["pre_context"] == ["    primary_txn = batch.get('primary_transaction')"]
    assert frame["post_context"] == [""]


def test_fastapi_webhook_endpoints_signature_sync_async_and_metrics() -> None:
    secret = "whsec_live_test"
    orchestrator = AutoRemediationOrchestrator(
        config=OrchestratorConfig(webhook_secret=secret, default_dry_run=False),
        github_client=_make_mock_github_delivery_client(),
        agent=_make_fake_gemini_agent(),
    )
    app = create_app(orchestrator)
    client = TestClient(app)

    raw_event = json.loads(
        (settings.fixtures_dir / "sentry_discount_none_bug.json").read_text(encoding="utf-8")
    )
    body_bytes = json.dumps(
        {"action": "created", "data": {"error": {**raw_event, "issue_id": "HOOK-99"}}}
    ).encode("utf-8")

    # 1. Invalid signature -> HTTP 401
    bad_res = client.post(
        "/api/webhooks/sentry?sync=true",
        content=body_bytes,
        headers={
            "Content-Type": "application/json",
            "Sentry-Hook-Resource": "error",
            "Sentry-Hook-Signature": "invalid_sig",
        },
    )
    assert bad_res.status_code == 401

    # 2. Valid signature (sync=true) -> HTTP 200 with PR #42
    valid_sig = hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
    ok_res = client.post(
        "/api/webhooks/sentry?sync=true",
        content=body_bytes,
        headers={
            "Content-Type": "application/json",
            "Sentry-Hook-Resource": "error",
            "Sentry-Hook-Signature": valid_sig,
        },
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["pr_number"] == 42

    # 3. Async mode (default sync=false) -> HTTP 202 Accepted
    async_res = client.post(
        "/api/webhooks/sentry",
        content=body_bytes,
        headers={
            "Content-Type": "application/json",
            "Sentry-Hook-Resource": "error",
            "Sentry-Hook-Signature": valid_sig,
        },
    )
    assert async_res.status_code == 202
    assert async_res.json()["status"] == "accepted"

    # 4. Runs & Metrics endpoints
    runs_res = client.get("/api/remediation/runs")
    assert runs_res.status_code == 200
    assert runs_res.json()["count"] >= 1

    metrics_res = client.get("/api/remediation/metrics")
    assert metrics_res.status_code == 200
    assert metrics_res.json()["completed_runs"] == 1
