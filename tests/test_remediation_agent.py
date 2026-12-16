"""
Automated Evaluation & Unit Test Suite for Package 4 (Gemini Remediation Agent).

Validates:
1. Context retrieval path resolution and per-file caching on multi-frame stacks (Scenario 4).
2. Zero US PII egress inside prompts built from all 4 real Sentry fixtures.
3. Deterministic search-and-replace patch application + Python AST syntax gate.
4. Full `GeminiRemediationAgent.resolve_event()` -> `GitHubClient.deliver_remediation_pr(dry_run=True)`
   integration using a mocked `google-genai` client and mocked GitHub REST API.
"""

import base64
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from dummy_app.config import settings
from remediation_agent.agent import (
    AgentConfig,
    CodePatch,
    GeminiRemediationAgent,
    RemediationAgentError,
    RemediationPlan,
    UnitTestFile,
    apply_patches_to_snapshots,
    build_remediation_prompt,
    extract_in_app_frames,
    resolve_repo_path,
    retrieve_repo_context,
)
from remediation_agent.github import GitHubClient, GitHubConfig, SyntaxValidationError
from remediation_agent.sanitizer import sanitize_sentry_event

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_local_repo_mock_github_client(
    call_counter: list[str] | None = None,
) -> GitHubClient:
    """
    Create a `GitHubClient` whose GET /contents/ endpoints read real local files from this repo
    via `httpx.MockTransport`, enabling faithful offline evaluation of Package 4.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if call_counter is not None:
            call_counter.append(f"{request.method} {request.url.path}")
        prefix = "/repos/vitoresende/poc-auto-remediation/contents/"
        if request.method == "GET" and request.url.path.startswith(prefix):
            rel_path = request.url.path[len(prefix) :]
            local_file = REPO_ROOT / rel_path
            if not local_file.exists():
                return httpx.Response(404, json={"message": "Not Found"})
            encoded = base64.b64encode(local_file.read_bytes()).decode("ascii")
            return httpx.Response(
                200,
                json={
                    "sha": f"sha_{rel_path}",
                    "encoding": "base64",
                    "content": encoded,
                },
            )
        return httpx.Response(500, json={"message": f"Unexpected call: {request.url}"})

    cfg = GitHubConfig(
        token="github_pat_mock_123",
        repository="vitoresende/poc-auto-remediation",
        base_branch="main",
    )
    mock_http = httpx.Client(base_url=cfg.api_base_url, transport=httpx.MockTransport(handler))
    return GitHubClient(config=cfg, http_client=mock_http)


class _FakeGeminiModels:
    """Fake `client.models` implementing `generate_content` for offline agent tests."""

    def __init__(self, plan: RemediationPlan) -> None:
        self.plan = plan
        self.captured_calls: list[dict[str, Any]] = []

    def generate_content(
        self,
        *,
        model: str,
        contents: str,
        config: Any,
    ) -> Any:
        self.captured_calls.append({"model": model, "contents": contents, "config": config})
        return SimpleNamespace(
            text=self.plan.model_dump_json(),
            parsed=self.plan,
            usage_metadata=SimpleNamespace(
                prompt_token_count=1200,
                candidates_token_count=350,
                total_token_count=1550,
            ),
        )


def test_resolve_repo_path_handles_abs_path_and_relative_filename() -> None:
    assert (
        resolve_repo_path(
            {
                "filename": "dummy_app/services/checkout_service.py",
                "abs_path": "/home/user/repo/src/dummy_app/services/checkout_service.py",
            }
        )
        == "src/dummy_app/services/checkout_service.py"
    )
    assert (
        resolve_repo_path({"filename": "dummy_app/main.py"})
        == "src/dummy_app/main.py"
    )
    assert (
        resolve_repo_path({"filename": "tests/test_dummy_app.py"})
        == "tests/test_dummy_app.py"
    )


def test_retrieve_repo_context_caches_file_fetches_on_multi_frame_stack() -> None:
    fixture_path = settings.fixtures_dir / "sentry_breadcrumb_flood_settlement.json"
    raw_event = json.loads(fixture_path.read_text(encoding="utf-8"))
    sanitized = sanitize_sentry_event(raw_event)

    frames = extract_in_app_frames(sanitized, max_frames=3)
    assert len(frames) == 3
    assert frames[0]["function"] == "_extract_primary_transaction"

    calls: list[str] = []
    gh_client = _make_local_repo_mock_github_client(call_counter=calls)
    retrieved = retrieve_repo_context(
        sanitized_event=sanitized,
        github_client=gh_client,
        lines_before=20,
        lines_after=20,
        max_frames=3,
    )

    assert len(retrieved) == 3
    # All 3 frames live in auth_billing_service.py -> only 1 GitHub GET should occur!
    assert len(calls) == 1
    assert all(ctx.repo_path == "src/dummy_app/services/auth_billing_service.py" for ctx in retrieved)
    assert ">>>" in retrieved[0].snippet_with_line_numbers


def test_retrieve_repo_context_supports_sentry_rest_api_camelcase_frames() -> None:
    """
    Verify Sentry REST API camelCase frame fields (`lineNo`, `absPath`, `inApp`) are resolved
    accurately so context windows center on the true crashing line instead of falling back to line 1.
    """
    camel_event = {
        "exception": {
            "values": [
                {
                    "type": "AttributeError",
                    "value": "'NoneType' object has no attribute 'strip'",
                    "stacktrace": {
                        "frames": [
                            {
                                "filename": "uvicorn/protocols/http/httptools_impl.py",
                                "absPath": "/usr/local/lib/python3.12/site-packages/uvicorn/protocols/http/httptools_impl.py",
                                "function": "run_asgi",
                                "lineNo": 401,
                                "inApp": False,
                            },
                            {
                                "filename": "dummy_app/services/auth_billing_service.py",
                                "absPath": "/app/src/dummy_app/services/auth_billing_service.py",
                                "function": "_extract_primary_transaction",
                                "lineNo": 109,
                                "inApp": True,
                            },
                        ]
                    },
                }
            ]
        }
    }

    frames = extract_in_app_frames(camel_event, max_frames=3)
    assert len(frames) == 1
    assert frames[0]["function"] == "_extract_primary_transaction"
    assert resolve_repo_path(frames[0]) == "src/dummy_app/services/auth_billing_service.py"

    gh_client = _make_local_repo_mock_github_client()
    retrieved = retrieve_repo_context(
        sanitized_event=camel_event,
        github_client=gh_client,
        lines_before=15,
        lines_after=15,
        max_frames=3,
    )

    assert len(retrieved) == 1
    ctx = retrieved[0]
    assert ctx.repo_path == "src/dummy_app/services/auth_billing_service.py"
    assert ctx.lineno == 109
    assert ctx.window_start <= 109 <= ctx.window_end
    assert ">>>  109 |" in ctx.snippet_with_line_numbers
    assert "raw_settlement_code.strip().upper()" in ctx.snippet_with_line_numbers


def test_prompt_built_from_all_four_fixtures_contains_zero_raw_pii() -> None:
    forbidden_samples = [
        "412-88-9012",
        "521-44-7789",
        "912-70-1234",
        "12-3456789",
        "4532-7788-9900-1234",
        "3782-822463-10005",
        "021000021",
        "SuperSecretPassword!2026#Prod",
        "ProdDbPass99!",
        "jane.doe@enterprise.io",
        "anna.costa@fintech.io",
    ]
    gh_client = _make_local_repo_mock_github_client()

    for fixture_file in sorted(settings.fixtures_dir.glob("sentry_*.json")):
        raw_event = json.loads(fixture_file.read_text(encoding="utf-8"))
        sanitized = sanitize_sentry_event(raw_event)
        contexts = retrieve_repo_context(sanitized, gh_client, lines_before=15, lines_after=15)
        prompt = build_remediation_prompt(sanitized, contexts)

        for secret in forbidden_samples:
            assert secret not in prompt, (
                f"Raw PII '{secret}' leaked into Gemini prompt for {fixture_file.name}"
            )


def test_patch_applier_rejects_missing_snippet_invalid_test_path_and_broken_syntax() -> None:
    fixture_path = settings.fixtures_dir / "sentry_discount_none_bug.json"
    sanitized = sanitize_sentry_event(json.loads(fixture_path.read_text(encoding="utf-8")))
    gh_client = _make_local_repo_mock_github_client()
    contexts = retrieve_repo_context(sanitized, gh_client, lines_before=15, lines_after=15)

    valid_test = UnitTestFile(
        path="tests/test_remediation_discount.py",
        content="def test_ok() -> None:\n    assert True\n",
        commit_message="test: add test",
    )

    # 1. Non-matching snippet fails cleanly
    with pytest.raises(RemediationAgentError, match="not found verbatim"):
        apply_patches_to_snapshots(
            patches=[
                CodePatch(
                    path="src/dummy_app/services/checkout_service.py",
                    original_snippet="this_line_does_not_exist_anywhere()",
                    replacement_snippet="pass",
                    commit_message="fix: missing",
                )
            ],
            retrieved_frames=contexts,
            unit_test=valid_test,
        )

    # 2. Unit test outside tests/ directory is blocked
    with pytest.raises(RemediationAgentError, match="under 'tests/'"):
        apply_patches_to_snapshots(
            patches=[
                CodePatch(
                    path="src/dummy_app/services/checkout_service.py",
                    original_snippet='    discount_block = order_payload["discount"]',
                    replacement_snippet='    discount_block = order_payload.get("discount") or {}',
                    commit_message="fix: guard None",
                )
            ],
            retrieved_frames=contexts,
            unit_test=UnitTestFile(
                path="src/evil_overwrite.py",
                content="x = 1\n",
                commit_message="bad path",
            ),
        )

    # 3. Syntactically broken replacement triggers AST SyntaxValidationError
    with pytest.raises(SyntaxValidationError):
        apply_patches_to_snapshots(
            patches=[
                CodePatch(
                    path="src/dummy_app/services/checkout_service.py",
                    original_snippet='    discount_block = order_payload["discount"]',
                    replacement_snippet="    discount_block = (((broken syntax",
                    commit_message="fix: broken",
                )
            ],
            retrieved_frames=contexts,
            unit_test=valid_test,
        )


def test_gemini_agent_end_to_end_resolve_and_pr_dry_run() -> None:
    fixture_path = settings.fixtures_dir / "sentry_discount_none_bug.json"
    raw_event = json.loads(fixture_path.read_text(encoding="utf-8"))

    mock_plan = RemediationPlan(
        pr_title="fix(checkout): safely handle missing or None promotional discount",
        rca_summary=(
            "`apply_promotional_discount` indexed `order_payload['discount']['percentage']` "
            "without checking if `discount` was `None`, causing a `TypeError`."
        ),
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
                commit_message="fix(checkout): default None discount block to 0% discount",
            )
        ],
        unit_test=UnitTestFile(
            path="tests/test_remediation_discount_none.py",
            content=(
                "from dummy_app.services.checkout_service import apply_promotional_discount\n\n\n"
                "def test_apply_promotional_discount_handles_none_discount() -> None:\n"
                '    result = apply_promotional_discount({"subtotal": 100.0, "discount": None})\n'
                '    assert result["discount_amount"] == 0.0\n'
                '    assert result["final_total"] == 100.0\n'
            ),
            commit_message="test(checkout): add regression test for None discount",
        ),
    )

    fake_models = _FakeGeminiModels(plan=mock_plan)
    fake_genai_client = SimpleNamespace(models=fake_models)
    gh_client = _make_local_repo_mock_github_client()

    agent = GeminiRemediationAgent(
        config=AgentConfig(api_key="fake-key", model="gemini-3-flash-preview"),
        genai_client=fake_genai_client,
    )

    output = agent.resolve_event(
        sentry_event=raw_event,
        github_client=gh_client,
        issue_id="SENTRY-1042",
    )

    # 1. Verify Gemini was called with sanitized prompt (ZERO raw SSN / credit card)
    assert len(fake_models.captured_calls) == 1
    sent_prompt = fake_models.captured_calls[0]["contents"]
    assert "412-88-9012" not in sent_prompt
    assert "4532-7788-9900-1234" not in sent_prompt
    assert "[MASKED_US_SSN]" in sent_prompt

    # 2. Verify token usage & validated FileChanges
    assert output.token_usage.total_tokens == 1550
    assert len(output.file_changes) == 2
    assert output.file_changes[0].path == "src/dummy_app/services/checkout_service.py"
    assert 'order_payload.get("discount") or {}' in output.file_changes[0].new_content
    assert output.file_changes[1].path == "tests/test_remediation_discount_none.py"

    # 3. Verify seamless handoff to Package 3 GitHubClient (dry_run)
    pr_request = agent.to_pull_request_request(
        output,
        sentry_issue_url="https://sentry.io/organizations/demo/issues/1042/",
    )
    pr_preview = gh_client.deliver_remediation_pr(pr_request, dry_run=True)
    assert pr_preview.dry_run is True
    assert pr_preview.branch_name == "fix/sentry-issue-sentry-1042"
    assert "HUMAN-IN-THE-LOOP REVIEW REQUIRED" in pr_preview.pr_body
    assert "gemini-3-flash-preview" in pr_preview.pr_body
    assert "1550 total" in pr_preview.pr_body
