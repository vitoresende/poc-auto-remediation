"""Gemini Auto-Remediation Agent & Context Retrieval (Package 4)."""

from remediation_agent.agent.context_retriever import (
    extract_exception_summary,
    extract_in_app_frames,
    resolve_repo_path,
    retrieve_repo_context,
)
from remediation_agent.agent.models import (
    DEFAULT_GEMINI_MODEL,
    AgentConfig,
    CodePatch,
    RemediationAgentError,
    RemediationOutput,
    RemediationPlan,
    RetrievedFrameContext,
    TokenUsage,
    UnitTestFile,
)
from remediation_agent.agent.patch_applier import apply_patches_to_snapshots
from remediation_agent.agent.prompt_builder import (
    SYSTEM_INSTRUCTION,
    build_remediation_prompt,
)
from remediation_agent.agent.resolver import GeminiRemediationAgent

__all__ = [
    "DEFAULT_GEMINI_MODEL",
    "SYSTEM_INSTRUCTION",
    "AgentConfig",
    "CodePatch",
    "GeminiRemediationAgent",
    "RemediationAgentError",
    "RemediationOutput",
    "RemediationPlan",
    "RetrievedFrameContext",
    "TokenUsage",
    "UnitTestFile",
    "apply_patches_to_snapshots",
    "build_remediation_prompt",
    "extract_exception_summary",
    "extract_in_app_frames",
    "resolve_repo_path",
    "retrieve_repo_context",
]
