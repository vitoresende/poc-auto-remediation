"""Data models, structured output schemas, and exceptions for the Gemini Remediation Agent (Package 4)."""

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from remediation_agent.github.models import FileChange

BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent
load_dotenv(BASE_DIR / ".env")

DEFAULT_GEMINI_MODEL = "gemini-3-flash-preview"


class RemediationAgentError(RuntimeError):
    """Raised when the remediation agent cannot retrieve context, invoke Gemini, or apply patches."""


@dataclass
class AgentConfig:
    """Runtime configuration for the Gemini-based Auto-Remediation Agent."""

    api_key: str = field(default_factory=lambda: os.environ.get("GEMINI_API_KEY", "").strip())
    model: str = field(
        default_factory=lambda: os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip()
        or DEFAULT_GEMINI_MODEL
    )
    temperature: float = 0.1
    context_lines_before: int = 35
    context_lines_after: int = 35
    max_frames: int = 3
    source_root_prefix: str = "src"

    def validate(self) -> None:
        """Verify that `GEMINI_API_KEY` is configured before calling Gemini."""
        if not self.api_key:
            raise RemediationAgentError(
                "GEMINI_API_KEY is not configured. Set it in your .env file."
            )


class CodePatch(BaseModel):
    """A surgical search-and-replace patch targeting an existing repository file."""

    path: str = Field(
        description="Repository-relative file path (e.g., 'src/dummy_app/services/checkout_service.py')."
    )
    original_snippet: str = Field(
        description="Exact contiguous block of existing lines from the file to be replaced (verbatim)."
    )
    replacement_snippet: str = Field(
        description="Corrected replacement lines preserving surrounding indentation and contracts."
    )
    commit_message: str = Field(
        description="Conventional commit message summarizing the fix (e.g., 'fix(checkout): guard None discount')."
    )


class UnitTestFile(BaseModel):
    """Regression unit test file generated alongside the code fix."""

    path: str = Field(
        description="Repository-relative path under 'tests/' (e.g., 'tests/test_remediation_discount_bug.py')."
    )
    content: str = Field(
        description="Complete valid Python pytest module with all imports at the top (module level)."
    )
    commit_message: str = Field(
        description="Conventional commit message for the regression test (e.g., 'test(checkout): add regression test')."
    )


class RemediationPlan(BaseModel):
    """Structured JSON output returned by Gemini for RCA, Patch, and Unit Tests (Package 4.1)."""

    pr_title: str = Field(
        description="Short conventional Pull Request title (e.g., 'fix(checkout): handle None promotional discount')."
    )
    rca_summary: str = Field(
        description="Clear English Markdown Root Cause Analysis explaining why the failure occurred and how the patch resolves it."
    )
    confidence: Literal["high", "medium", "low"] = Field(
        description="Agent confidence level in the proposed remediation."
    )
    patches: list[CodePatch] = Field(
        min_length=1,
        description="One or more surgical search-and-replace edits fixing the root cause.",
    )
    unit_test: UnitTestFile = Field(
        description="Standalone pytest regression test verifying both the bug edge case and a valid path."
    )


class TokenUsage(BaseModel):
    """Token consumption metrics returned by Gemini for PoC observability (Package 5.3)."""

    prompt_tokens: int = 0
    candidates_tokens: int = 0
    total_tokens: int = 0


class RetrievedFrameContext(BaseModel):
    """Bounded source code context retrieved from GitHub for a single stack trace frame."""

    repo_path: str
    function: str
    lineno: int
    window_start: int
    window_end: int
    total_lines: int
    snippet_with_line_numbers: str
    full_content: str


class RemediationOutput(BaseModel):
    """Complete result of running Package 4 on a Sentry error event."""

    issue_id: str
    model: str
    exception_type: str
    exception_value: str
    plan: RemediationPlan
    file_changes: list[FileChange]
    retrieved_frames: list[RetrievedFrameContext]
    token_usage: TokenUsage
    elapsed_ms: float
