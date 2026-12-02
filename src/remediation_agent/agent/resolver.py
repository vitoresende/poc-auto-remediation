"""
Gemini Auto-Remediation Agent Orchestrator (Package 4).

Connects:
  Raw/Sanitized Sentry Event
    -> Mandatory Package 2 Deterministic PII Sanitizer (Zero PII egress guardrail)
    -> Package 4.2 GitHub Context Retrieval (50-100 line windows)
    -> Package 4.1 Structured Output Prompt via Official `google-genai` SDK
    -> Deterministic Patch Application + Python AST Validation
    -> Ready-to-deliver `PullRequestRequest` for Package 3 (`GitHubClient`)
"""

import time
from typing import Any

from google import genai
from google.genai import types

from remediation_agent.agent.context_retriever import (
    extract_exception_summary,
    retrieve_repo_context,
)
from remediation_agent.agent.models import (
    AgentConfig,
    RemediationAgentError,
    RemediationOutput,
    RemediationPlan,
    TokenUsage,
)
from remediation_agent.agent.patch_applier import apply_patches_to_snapshots
from remediation_agent.agent.prompt_builder import (
    SYSTEM_INSTRUCTION,
    build_remediation_prompt,
)
from remediation_agent.github.client import GitHubClient
from remediation_agent.github.models import PullRequestRequest
from remediation_agent.sanitizer import sanitize_sentry_event


def _extract_token_usage(response: Any) -> TokenUsage:
    """Safely extract prompt/candidate/total token counts from a Gemini SDK response."""
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return TokenUsage()
    prompt_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
    candidates_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
    total_tokens = int(
        getattr(usage, "total_token_count", 0) or (prompt_tokens + candidates_tokens)
    )
    return TokenUsage(
        prompt_tokens=prompt_tokens,
        candidates_tokens=candidates_tokens,
        total_tokens=total_tokens,
    )


def _parse_remediation_plan(response: Any) -> RemediationPlan:
    """Extract and validate a `RemediationPlan` from a Gemini SDK structured response."""
    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, RemediationPlan):
        return parsed
    if isinstance(parsed, dict):
        return RemediationPlan.model_validate(parsed)

    raw_text = getattr(response, "text", None)
    if not raw_text or not isinstance(raw_text, str):
        raise RemediationAgentError(
            "Gemini returned an empty response without structured JSON content."
        )

    try:
        return RemediationPlan.model_validate_json(raw_text)
    except Exception as exc:
        raise RemediationAgentError(
            f"Failed to parse structured RemediationPlan JSON from Gemini: {exc}"
        ) from exc


class GeminiRemediationAgent:
    """Autonomous Root Cause Analysis, Code Patching, and Unit Test Generator powered by Gemini."""

    def __init__(
        self,
        config: AgentConfig | None = None,
        genai_client: Any | None = None,
    ) -> None:
        self.config = config or AgentConfig()
        if genai_client is not None:
            self._genai_client = genai_client
        else:
            self.config.validate()
            self._genai_client = genai.Client(api_key=self.config.api_key)

    def resolve_event(
        self,
        sentry_event: dict[str, Any],
        github_client: GitHubClient,
        issue_id: str,
        ref: str | None = None,
    ) -> RemediationOutput:
        """
        End-to-end Package 4 remediation pipeline:
        1. Unconditionally scrubs PII locally via Package 2 (`sanitize_sentry_event`).
        2. Retrieves bounded repository code windows from GitHub for the failing stack frames.
        3. Calls Gemini with Pydantic structured output (`RemediationPlan`).
        4. Applies patches verbatim and validates Python syntax via `ast.parse`.
        """
        started_at = time.perf_counter()

        # 1. Mandatory deterministic PII sanitization guardrail (idempotent, <2ms, No-LLM)
        sanitized_event = sanitize_sentry_event(sentry_event)
        exc_type, exc_value = extract_exception_summary(sanitized_event)

        # 2. Retrieve bounded 50-100 line source windows from GitHub
        retrieved_frames = retrieve_repo_context(
            sanitized_event=sanitized_event,
            github_client=github_client,
            lines_before=self.config.context_lines_before,
            lines_after=self.config.context_lines_after,
            max_frames=self.config.max_frames,
            source_root_prefix=self.config.source_root_prefix,
            ref=ref,
        )

        # 3. Assemble token-efficient structured prompt
        user_prompt = build_remediation_prompt(
            sanitized_event=sanitized_event,
            retrieved_frames=retrieved_frames,
        )

        # 4. Invoke Gemini using official google-genai SDK with strict JSON schema
        try:
            response = self._genai_client.models.generate_content(
                model=self.config.model,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_INSTRUCTION,
                    temperature=self.config.temperature,
                    response_mime_type="application/json",
                    response_schema=RemediationPlan,
                ),
            )
        except Exception as exc:
            raise RemediationAgentError(
                f"Gemini API call failed for model '{self.config.model}': {exc}"
            ) from exc

        plan = _parse_remediation_plan(response)
        token_usage = _extract_token_usage(response)

        # 5. Apply verbatim search-and-replace patches + AST validation
        file_changes = apply_patches_to_snapshots(
            patches=plan.patches,
            retrieved_frames=retrieved_frames,
            unit_test=plan.unit_test,
        )

        elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 2)
        return RemediationOutput(
            issue_id=issue_id,
            model=self.config.model,
            exception_type=exc_type,
            exception_value=exc_value,
            plan=plan,
            file_changes=file_changes,
            retrieved_frames=retrieved_frames,
            token_usage=token_usage,
            elapsed_ms=elapsed_ms,
        )

    @staticmethod
    def to_pull_request_request(
        output: RemediationOutput,
        sentry_issue_url: str | None = None,
        draft: bool = False,
    ) -> PullRequestRequest:
        """Convert a validated `RemediationOutput` into a Package 3 `PullRequestRequest`."""
        rca_with_metrics = (
            f"{output.plan.rca_summary.strip()}\n\n"
            "### Agent Diagnostics\n"
            f"- **Model:** `{output.model}`\n"
            f"- **Confidence:** `{output.plan.confidence}`\n"
            f"- **Token Usage:** {output.token_usage.total_tokens} total "
            f"({output.token_usage.prompt_tokens} prompt + {output.token_usage.candidates_tokens} output)\n"
            f"- **Processing Time:** {output.elapsed_ms:.1f} ms"
        )
        return PullRequestRequest(
            issue_id=output.issue_id,
            sentry_issue_url=sentry_issue_url,
            title=output.plan.pr_title,
            rca_summary=rca_with_metrics,
            changes=output.file_changes,
            exception_type=output.exception_type,
            exception_value=output.exception_value,
            draft=draft,
        )
