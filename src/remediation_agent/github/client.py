"""
GitHub Delivery & Context Retrieval Engine (Package 3.2).

Provides deterministic GitHub REST API operations for:
1. Reading source files and extracting bounded context windows (50-100 lines) for Package 4.
2. Validating Python/JSON syntax locally before touching remote branches.
3. Creating standardized remediation branches (`fix/sentry-issue-<id>`).
4. Committing patches and unit tests, and opening traceable Pull Requests with
   mandatory Human-in-the-Loop review markers.
"""

import base64
import re
from typing import Any

import httpx

from remediation_agent.github.models import (
    CodeContextWindow,
    FileChange,
    FileSnapshot,
    GitHubClientError,
    GitHubConfig,
    PullRequestRequest,
    PullRequestResult,
)
from remediation_agent.github.validator import validate_file_changes

RE_INVALID_BRANCH_CHARS = re.compile(r"[^a-zA-Z0-9._-]+")


def build_fix_branch_name(issue_id: str, suffix: str | None = None) -> str:
    """
    Build a standardized remediation branch name: `fix/sentry-issue-<id>`.

    Sanitizes arbitrary Sentry issue IDs into valid Git ref names.
    """
    cleaned_id = RE_INVALID_BRANCH_CHARS.sub("-", issue_id.strip()).strip("-.").lower()
    if not cleaned_id:
        cleaned_id = "unknown"
    branch = f"fix/sentry-issue-{cleaned_id}"
    if suffix:
        cleaned_suffix = RE_INVALID_BRANCH_CHARS.sub("-", suffix.strip()).strip("-.").lower()
        if cleaned_suffix:
            branch = f"{branch}-{cleaned_suffix}"
    return branch


def format_remediation_pr_body(
    issue_id: str,
    rca_summary: str,
    committed_files: list[str],
    sentry_issue_url: str | None = None,
    exception_type: str | None = None,
    exception_value: str | None = None,
) -> str:
    """
    Format a traceable Pull Request description containing the RCA explanation,
    Sentry issue reference, and mandatory Human-in-the-Loop review markers.
    """
    sentry_link_line = (
        f"- **Sentry Issue:** [{issue_id}]({sentry_issue_url})"
        if sentry_issue_url
        else f"- **Sentry Issue ID:** `{issue_id}`"
    )
    exception_line = ""
    if exception_type or exception_value:
        exc_label = f"`{exception_type or 'Exception'}`"
        if exception_value:
            exc_label = f"{exc_label}: `{exception_value}`"
        exception_line = f"\n- **Captured Exception:** {exc_label}"

    files_markdown = "\n".join(f"- `{path}`" for path in committed_files)

    return (
        "> [!WARNING]\n"
        "> **HUMAN-IN-THE-LOOP REVIEW REQUIRED**\n"
        "> This Pull Request was generated autonomously by the **Auto-Remediation Agent** "
        "from a sanitized Sentry event. A human engineer MUST review the Root Cause Analysis, "
        "code diff, and CI test results before merging.\n\n"
        "## Incident Traceability\n"
        f"{sentry_link_line}"
        f"{exception_line}\n"
        "- **PII Protection:** Input payload scrubbed deterministically (Package 2 — No-LLM) "
        "prior to model analysis.\n\n"
        "## Root Cause Analysis (RCA)\n"
        f"{rca_summary.strip()}\n\n"
        "## Modified / Added Files\n"
        f"{files_markdown}\n\n"
        "## Human Reviewer Checklist\n"
        "- [ ] Confirm the fix addresses the root cause without breaking existing contracts.\n"
        "- [ ] Verify the added/updated unit tests cover the failing edge case.\n"
        "- [ ] Confirm GitHub Actions CI (`ruff check` & `pytest`) passed.\n"
    )


class GitHubClient:
    """Synchronous GitHub REST API v3 client for repository context retrieval and PR delivery."""

    def __init__(
        self,
        config: GitHubConfig | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.config = config or GitHubConfig()
        self.config.validate()
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            base_url=self.config.api_base_url.rstrip("/"),
            headers={
                "Authorization": f"Bearer {self.config.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "poc-auto-remediation-agent/0.1.0",
            },
            timeout=self.config.timeout_seconds,
        )

    def __enter__(self) -> "GitHubClient":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP client if owned by this instance."""
        if self._owns_client:
            self._client.close()

    @property
    def _repo_prefix(self) -> str:
        return f"/repos/{self.config.repository}"

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> dict[str, Any] | None:
        """Execute an authenticated GitHub REST API call and raise structured errors."""
        try:
            response = self._client.request(
                method=method,
                url=path,
                params=params,
                json=json_body,
            )
        except httpx.HTTPError as exc:
            raise GitHubClientError(f"Network error calling GitHub API ({method} {path}): {exc}") from exc

        if allow_404 and response.status_code == 404:
            return None

        if response.status_code >= 400:
            detail = response.text
            try:
                payload = response.json()
                if isinstance(payload, dict) and payload.get("message"):
                    detail = str(payload["message"])
                    if payload.get("errors"):
                        detail = f"{detail} ({payload['errors']})"
            except ValueError:
                pass
            raise GitHubClientError(
                message=f"GitHub API {method} {path} failed with HTTP {response.status_code}: {detail}",
                status_code=response.status_code,
            )

        if not response.content:
            return {}
        return response.json()

    def get_repository_info(self) -> dict[str, Any]:
        """Fetch repository metadata to verify credentials and permissions."""
        data = self._request("GET", self._repo_prefix)
        assert data is not None
        return data

    def get_branch_sha(self, branch_name: str | None = None) -> str:
        """Retrieve the HEAD commit SHA for a repository branch."""
        target_branch = branch_name or self.config.base_branch
        data = self._request("GET", f"{self._repo_prefix}/git/ref/heads/{target_branch}")
        assert data is not None
        sha = data.get("object", {}).get("sha")
        if not sha:
            raise GitHubClientError(f"Could not resolve HEAD SHA for branch '{target_branch}'.")
        return str(sha)

    def create_branch(
        self,
        branch_name: str,
        from_branch: str | None = None,
    ) -> str:
        """Create a new Git branch from `from_branch` (defaults to `config.base_branch`)."""
        base_sha = self.get_branch_sha(from_branch or self.config.base_branch)
        self._request(
            "POST",
            f"{self._repo_prefix}/git/refs",
            json_body={
                "ref": f"refs/heads/{branch_name}",
                "sha": base_sha,
            },
        )
        return base_sha

    def get_file(
        self,
        path: str,
        ref: str | None = None,
    ) -> FileSnapshot:
        """Read and UTF-8 decode a file from the GitHub repository at the specified ref."""
        target_ref = ref or self.config.base_branch
        clean_path = path.lstrip("/")
        data = self._request(
            "GET",
            f"{self._repo_prefix}/contents/{clean_path}",
            params={"ref": target_ref},
        )
        assert data is not None
        encoded_content = data.get("content", "")
        encoding = data.get("encoding", "base64")
        if encoding != "base64":
            raise GitHubClientError(
                f"Unsupported GitHub content encoding '{encoding}' for '{clean_path}'."
            )

        decoded_bytes = base64.b64decode(encoded_content)
        return FileSnapshot(
            path=clean_path,
            sha=str(data["sha"]),
            content=decoded_bytes.decode("utf-8"),
            ref=target_ref,
        )

    def get_code_context_window(
        self,
        path: str,
        target_line: int,
        lines_before: int = 35,
        lines_after: int = 35,
        ref: str | None = None,
    ) -> CodeContextWindow:
        """
        Retrieve a bounded source-code window (default ~70 lines) centered around `target_line`.

        Highlights the exact failing line with `>>>` for high-precision LLM Root Cause Analysis.
        """
        snapshot = self.get_file(path=path, ref=ref)
        all_lines = snapshot.content.splitlines()
        total_lines = len(all_lines)

        if total_lines == 0:
            return CodeContextWindow(
                path=snapshot.path,
                ref=snapshot.ref,
                target_line=target_line,
                start_line=1,
                end_line=0,
                total_lines=0,
                snippet_with_line_numbers="",
            )

        clamped_target = max(1, min(target_line, total_lines))
        start_line = max(1, clamped_target - max(0, lines_before))
        end_line = min(total_lines, clamped_target + max(0, lines_after))

        formatted_lines: list[str] = []
        for line_no in range(start_line, end_line + 1):
            marker = ">>>" if line_no == clamped_target else "   "
            formatted_lines.append(f"{marker} {line_no:4d} | {all_lines[line_no - 1]}")

        return CodeContextWindow(
            path=snapshot.path,
            ref=snapshot.ref,
            target_line=clamped_target,
            start_line=start_line,
            end_line=end_line,
            total_lines=total_lines,
            snippet_with_line_numbers="\n".join(formatted_lines),
        )

    def _get_existing_file_sha(self, path: str, branch: str) -> str | None:
        """Return the blob SHA of an existing file on `branch`, or None if it does not exist."""
        clean_path = path.lstrip("/")
        data = self._request(
            "GET",
            f"{self._repo_prefix}/contents/{clean_path}",
            params={"ref": branch},
            allow_404=True,
        )
        if data is None:
            return None
        return str(data["sha"]) if data.get("sha") else None

    def upsert_file(
        self,
        path: str,
        content: str,
        message: str,
        branch: str,
        validate_syntax: bool = True,
    ) -> dict[str, Any]:
        """
        Create or update a file on `branch` via the GitHub Contents API.

        Validates Python/JSON syntax locally before making any API mutation.
        """
        clean_path = path.lstrip("/")
        if validate_syntax:
            validate_file_changes(
                [FileChange(path=clean_path, new_content=content, commit_message=message)]
            )

        existing_sha = self._get_existing_file_sha(path=clean_path, branch=branch)
        encoded_b64 = base64.b64encode(content.encode("utf-8")).decode("ascii")

        payload: dict[str, Any] = {
            "message": message,
            "content": encoded_b64,
            "branch": branch,
        }
        if existing_sha is not None:
            payload["sha"] = existing_sha

        data = self._request(
            "PUT",
            f"{self._repo_prefix}/contents/{clean_path}",
            json_body=payload,
        )
        assert data is not None
        return data

    def create_pull_request(
        self,
        title: str,
        body: str,
        head_branch: str,
        base_branch: str | None = None,
        draft: bool = False,
    ) -> dict[str, Any]:
        """Open a Pull Request on GitHub from `head_branch` into `base_branch`."""
        data = self._request(
            "POST",
            f"{self._repo_prefix}/pulls",
            json_body={
                "title": title,
                "body": body,
                "head": head_branch,
                "base": base_branch or self.config.base_branch,
                "draft": draft,
            },
        )
        assert data is not None
        return data

    def deliver_remediation_pr(
        self,
        pr_request: PullRequestRequest,
        dry_run: bool = False,
    ) -> PullRequestResult:
        """
        End-to-end Package 3 delivery workflow:
        1. Fail-fast local syntax validation on all candidate `FileChange` items.
        2. Build standardized branch name (`fix/sentry-issue-<id>`).
        3. Format traceable Pull Request body with Human-in-the-Loop markers.
        4. Unless `dry_run=True`, create the branch, commit every file, and open the PR.
        """
        validate_file_changes(pr_request.changes)

        branch_name = pr_request.branch_name or build_fix_branch_name(pr_request.issue_id)
        committed_paths = [change.path.lstrip("/") for change in pr_request.changes]
        pr_body = format_remediation_pr_body(
            issue_id=pr_request.issue_id,
            rca_summary=pr_request.rca_summary,
            committed_files=committed_paths,
            sentry_issue_url=pr_request.sentry_issue_url,
            exception_type=pr_request.exception_type,
            exception_value=pr_request.exception_value,
        )

        if dry_run:
            return PullRequestResult(
                branch_name=branch_name,
                base_branch=self.config.base_branch,
                committed_files=committed_paths,
                pr_title=pr_request.title,
                pr_body=pr_body,
                pr_number=None,
                pr_url=None,
                dry_run=True,
            )

        self.create_branch(branch_name=branch_name, from_branch=self.config.base_branch)

        for change in pr_request.changes:
            self.upsert_file(
                path=change.path,
                content=change.new_content,
                message=change.commit_message,
                branch=branch_name,
                validate_syntax=False,  # Already validated upfront
            )

        pr_response = self.create_pull_request(
            title=pr_request.title,
            body=pr_body,
            head_branch=branch_name,
            base_branch=self.config.base_branch,
            draft=pr_request.draft,
        )

        return PullRequestResult(
            branch_name=branch_name,
            base_branch=self.config.base_branch,
            committed_files=committed_paths,
            pr_title=pr_request.title,
            pr_body=pr_body,
            pr_number=int(pr_response["number"]),
            pr_url=str(pr_response["html_url"]),
            dry_run=False,
        )
