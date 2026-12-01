"""
Unit test suite for Package 3.2 (GitHub Delivery & Context Retrieval Engine).

Uses `httpx.MockTransport` to verify all GitHub REST API operations, Python AST
syntax validation, context window extraction, dry-run mode, and PR formatting
completely offline without touching the real GitHub repository.
"""

import base64
import json
from typing import Any

import httpx
import pytest

from remediation_agent.github import (
    FileChange,
    GitHubClient,
    GitHubClientError,
    GitHubConfig,
    PullRequestRequest,
    SyntaxValidationError,
    build_fix_branch_name,
    validate_file_changes,
    validate_json_syntax,
    validate_python_syntax,
)


def _make_mock_client(handler: Any) -> GitHubClient:
    """Create a `GitHubClient` backed by an `httpx.MockTransport`."""
    config = GitHubConfig(
        token="github_pat_mock_token_123",
        repository="vitoresende/poc-auto-remediation",
        base_branch="main",
    )
    mock_http = httpx.Client(
        base_url=config.api_base_url,
        transport=httpx.MockTransport(handler),
    )
    return GitHubClient(config=config, http_client=mock_http)


def test_build_fix_branch_name_sanitizes_issue_id() -> None:
    assert build_fix_branch_name("SENTRY-1042") == "fix/sentry-issue-sentry-1042"
    assert build_fix_branch_name("  Issue #99 / Prod  ") == "fix/sentry-issue-issue-99-prod"
    assert (
        build_fix_branch_name("404", suffix="retry 1")
        == "fix/sentry-issue-404-retry-1"
    )
    assert build_fix_branch_name("///") == "fix/sentry-issue-unknown"


def test_syntax_validators_accept_valid_and_reject_broken_code() -> None:
    validate_python_syntax("def add(a: int, b: int) -> int:\n    return a + b\n", "ok.py")
    validate_json_syntax('{"status": "ok"}', "ok.json")

    with pytest.raises(SyntaxValidationError) as py_exc:
        validate_python_syntax("def broken(:\n    return 1\n", "broken.py")
    assert py_exc.value.filename == "broken.py"
    assert py_exc.value.lineno == 1

    with pytest.raises(SyntaxValidationError) as json_exc:
        validate_json_syntax('{"unclosed": true', "broken.json")
    assert json_exc.value.filename == "broken.json"

    with pytest.raises(SyntaxValidationError):
        validate_file_changes([])


def test_get_file_and_code_context_window() -> None:
    sample_lines = [f"line_{i} = {i}" for i in range(1, 101)]
    sample_content = "\n".join(sample_lines) + "\n"
    encoded = base64.b64encode(sample_content.encode("utf-8")).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert (
            request.url.path
            == "/repos/vitoresende/poc-auto-remediation/contents/src/dummy_app/services/checkout_service.py"
        )
        assert request.url.params.get("ref") == "main"
        return httpx.Response(
            200,
            json={
                "sha": "blob_sha_abc123",
                "encoding": "base64",
                "content": encoded,
            },
        )

    client = _make_mock_client(handler)
    snapshot = client.get_file("src/dummy_app/services/checkout_service.py")
    assert snapshot.sha == "blob_sha_abc123"
    assert snapshot.content == sample_content

    window = client.get_code_context_window(
        path="src/dummy_app/services/checkout_service.py",
        target_line=50,
        lines_before=10,
        lines_after=10,
    )
    assert window.start_line == 40
    assert window.end_line == 60
    assert window.target_line == 50
    assert window.total_lines == 100
    assert ">>>   50 | line_50 = 50" in window.snippet_with_line_numbers
    assert "      40 | line_40 = 40" in window.snippet_with_line_numbers
    assert "      60 | line_60 = 60" in window.snippet_with_line_numbers


def test_deliver_remediation_pr_rejects_syntax_error_before_any_api_call() -> None:
    called_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_urls.append(str(request.url))
        return httpx.Response(200, json={})

    client = _make_mock_client(handler)
    bad_request = PullRequestRequest(
        issue_id="999",
        title="fix: broken syntax",
        rca_summary="Attempted fix with broken Python syntax.",
        changes=[
            FileChange(
                path="src/dummy_app/services/checkout_service.py",
                new_content="def apply_promotional_discount(:\n    pass\n",
                commit_message="fix: broken",
            )
        ],
    )

    with pytest.raises(SyntaxValidationError):
        client.deliver_remediation_pr(bad_request)

    assert called_urls == [], "No GitHub API calls should be made when AST validation fails"


def test_deliver_remediation_pr_dry_run_makes_no_mutations() -> None:
    called_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_urls.append(str(request.url))
        return httpx.Response(200, json={})

    client = _make_mock_client(handler)
    pr_req = PullRequestRequest(
        issue_id="SENTRY-42",
        sentry_issue_url="https://sentry.io/organizations/demo/issues/42/",
        title="fix(checkout): guard against NoneType discount",
        exception_type="TypeError",
        exception_value="'NoneType' object is not subscriptable",
        rca_summary="Default missing/null `discount` block to an empty dictionary.",
        changes=[
            FileChange(
                path="src/dummy_app/services/checkout_service.py",
                new_content="def safe_discount() -> float:\n    return 0.0\n",
                commit_message="fix(checkout): handle None discount",
            )
        ],
    )

    result = client.deliver_remediation_pr(pr_req, dry_run=True)
    assert result.dry_run is True
    assert result.branch_name == "fix/sentry-issue-sentry-42"
    assert result.pr_number is None
    assert result.pr_url is None
    assert "HUMAN-IN-THE-LOOP REVIEW REQUIRED" in result.pr_body
    assert "https://sentry.io/organizations/demo/issues/42/" in result.pr_body
    assert called_urls == []


def test_deliver_remediation_pr_end_to_end_creates_branch_commits_and_opens_pr() -> None:
    recorded_calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        recorded_calls.append((request.method, request.url.path, body))

        # 1. Resolve base branch HEAD SHA
        if request.method == "GET" and request.url.path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "main_head_sha_999"}})

        # 2. Create remediation branch
        if request.method == "POST" and request.url.path.endswith("/git/refs"):
            assert body == {
                "ref": "refs/heads/fix/sentry-issue-1042",
                "sha": "main_head_sha_999",
            }
            return httpx.Response(201, json={"ref": "refs/heads/fix/sentry-issue-1042"})

        # 3. Check existing file SHA for existing source file vs brand-new test file
        if request.method == "GET" and request.url.path.endswith("checkout_service.py"):
            return httpx.Response(200, json={"sha": "existing_file_sha_111"})
        if request.method == "GET" and request.url.path.endswith("test_checkout_fix.py"):
            return httpx.Response(404, json={"message": "Not Found"})

        # 4. Commit modified source file (must include sha) and new test file (must omit sha)
        if request.method == "PUT" and request.url.path.endswith("checkout_service.py"):
            assert body is not None
            assert body["sha"] == "existing_file_sha_111"
            assert body["branch"] == "fix/sentry-issue-1042"
            return httpx.Response(200, json={"commit": {"sha": "commit_sha_1"}})

        if request.method == "PUT" and request.url.path.endswith("test_checkout_fix.py"):
            assert body is not None
            assert "sha" not in body
            assert body["branch"] == "fix/sentry-issue-1042"
            return httpx.Response(201, json={"commit": {"sha": "commit_sha_2"}})

        # 5. Open Pull Request
        if request.method == "POST" and request.url.path.endswith("/pulls"):
            assert body is not None
            assert body["head"] == "fix/sentry-issue-1042"
            assert body["base"] == "main"
            assert "HUMAN-IN-THE-LOOP REVIEW REQUIRED" in body["body"]
            return httpx.Response(
                201,
                json={
                    "number": 7,
                    "html_url": "https://github.com/vitoresende/poc-auto-remediation/pull/7",
                },
            )

        return httpx.Response(500, json={"message": f"Unexpected call: {request.method} {request.url}"})

    client = _make_mock_client(handler)
    pr_req = PullRequestRequest(
        issue_id="1042",
        sentry_issue_url="https://sentry.io/organizations/demo/issues/1042/",
        title="fix(checkout): safely handle None promotional discount",
        exception_type="TypeError",
        exception_value="'NoneType' object is not subscriptable",
        rca_summary="`order_payload['discount']` was `None`, causing a crash when indexing `['percentage']`.",
        changes=[
            FileChange(
                path="src/dummy_app/services/checkout_service.py",
                new_content="def apply_promotional_discount(order: dict) -> float:\n    return 0.0\n",
                commit_message="fix(checkout): guard None discount block",
            ),
            FileChange(
                path="tests/test_checkout_fix.py",
                new_content="def test_none_discount() -> None:\n    assert True\n",
                commit_message="test(checkout): add regression test for None discount",
            ),
        ],
    )

    result = client.deliver_remediation_pr(pr_req, dry_run=False)
    assert result.dry_run is False
    assert result.pr_number == 7
    assert result.pr_url == "https://github.com/vitoresende/poc-auto-remediation/pull/7"
    assert result.branch_name == "fix/sentry-issue-1042"
    assert result.committed_files == [
        "src/dummy_app/services/checkout_service.py",
        "tests/test_checkout_fix.py",
    ]
    assert len(recorded_calls) == 7


def test_github_api_error_raises_structured_exception() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(403, json={"message": "Resource not accessible by personal access token"})

    client = _make_mock_client(handler)
    with pytest.raises(GitHubClientError) as exc_info:
        client.get_repository_info()

    assert exc_info.value.status_code == 403
    assert "Resource not accessible" in str(exc_info.value)
