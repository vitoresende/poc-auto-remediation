"""Data models and exceptions for the GitHub Delivery & Context Engine (Package 3)."""

from dataclasses import dataclass, field
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent
load_dotenv(BASE_DIR / ".env")


class GitHubClientError(RuntimeError):
    """Raised when a GitHub REST API operation fails."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class SyntaxValidationError(ValueError):
    """Raised when generated patch code fails local syntactic validation."""

    def __init__(
        self,
        message: str,
        filename: str,
        lineno: int | None = None,
        offset: int | None = None,
    ) -> None:
        super().__init__(message)
        self.filename = filename
        self.lineno = lineno
        self.offset = offset


@dataclass
class GitHubConfig:
    """Configuration for connecting to the target GitHub repository."""

    token: str = field(default_factory=lambda: os.environ.get("GITHUB_TOKEN", "").strip())
    repository: str = field(
        default_factory=lambda: os.environ.get("GITHUB_REPOSITORY", "").strip()
    )
    base_branch: str = field(
        default_factory=lambda: os.environ.get("GITHUB_BASE_BRANCH", "main").strip() or "main"
    )
    api_base_url: str = "https://api.github.com"
    timeout_seconds: float = 20.0

    def validate(self) -> None:
        """Ensure required GitHub credentials and repository slug are configured."""
        if not self.token:
            raise GitHubClientError("GITHUB_TOKEN is not configured.")
        if not self.repository or "/" not in self.repository:
            raise GitHubClientError(
                "GITHUB_REPOSITORY must be set in 'owner/repo' format."
            )


@dataclass
class FileSnapshot:
    """Represents a file retrieved from a specific GitHub repository ref."""

    path: str
    sha: str
    content: str
    ref: str


@dataclass
class CodeContextWindow:
    """Focused slice of source code surrounding a failing stack frame line."""

    path: str
    ref: str
    target_line: int
    start_line: int
    end_line: int
    total_lines: int
    snippet_with_line_numbers: str


@dataclass
class FileChange:
    """A single file modification or creation to be committed to a remediation branch."""

    path: str
    new_content: str
    commit_message: str


@dataclass
class PullRequestRequest:
    """Input payload for delivering an automated remediation Pull Request."""

    issue_id: str
    title: str
    rca_summary: str
    changes: list[FileChange]
    sentry_issue_url: str | None = None
    exception_type: str | None = None
    exception_value: str | None = None
    branch_name: str | None = None
    draft: bool = False


@dataclass
class PullRequestResult:
    """Result returned after delivering (or dry-running) a remediation Pull Request."""

    branch_name: str
    base_branch: str
    committed_files: list[str]
    pr_title: str
    pr_body: str
    pr_number: int | None = None
    pr_url: str | None = None
    dry_run: bool = False
