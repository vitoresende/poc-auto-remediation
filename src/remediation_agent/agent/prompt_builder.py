"""
Prompt Engineering for Structured RCA, Code Patches & Unit Tests (Package 4.1).

Builds token-efficient prompts strictly from deterministically sanitized Sentry
events and bounded GitHub repository code windows.
"""

import json
from typing import Any

from remediation_agent.agent.context_retriever import (
    extract_exception_summary,
    extract_in_app_frames,
)
from remediation_agent.agent.models import RetrievedFrameContext
from remediation_agent.sanitizer import sanitize_text

SYSTEM_INSTRUCTION = """You are a Staff Python Software Engineer acting as an autonomous Production Auto-Remediation Agent.

Your mission:
1. Perform a precise Root Cause Analysis (RCA) of a sanitized Sentry production error using the provided stack trace, breadcrumbs, and bounded repository source-code windows.
2. Propose minimal, surgical, production-safe code fixes (`patches`) that fix the root cause without breaking existing function signatures, return shapes, or happy-path behavior.
3. Generate a clean, standalone `pytest` regression test file (`unit_test`) that proves the failing edge case is fixed AND verifies normal happy-path behavior.

Strict Engineering Rules:
- EVERY `original_snippet` in `patches` MUST be copied verbatim (exact characters and indentation, WITHOUT the line-number prefixes like `>>>   44 | `) from the provided source code window so it can be applied deterministically.
- Keep `original_snippet` focused (3 to 15 lines) and uniquely identifiable within its target file.
- Do NOT introduce any hardcoded real PII or secrets in code or tests (use generic synthetic values like `"user@example.com"`).
- In `unit_test.content`, ALWAYS place ALL `import` statements at the very top of the file (module level). Never put imports inside functions.
- The generated unit test MUST pass completely offline via `poetry run pytest` (do not make external network calls).
- Write all prose, comments, commit messages, and `rca_summary` in clear English.
- Return ONLY JSON conforming strictly to the requested schema.
"""


def build_remediation_prompt(
    sanitized_event: dict[str, Any],
    retrieved_frames: list[RetrievedFrameContext],
) -> str:
    """
    Assemble a concise, structured user prompt from the sanitized Sentry event
    and bounded repository code context windows.
    """
    exc_type, exc_value = extract_exception_summary(sanitized_event)
    transaction = str(sanitized_event.get("transaction") or "unknown")
    environment = str(sanitized_event.get("environment") or "unknown")
    tags = sanitized_event.get("tags") or {}

    # Sanitized stack frames summary (excluding full raw source lines already in windows)
    frames_summary: list[dict[str, Any]] = []
    for frame in extract_in_app_frames(sanitized_event, max_frames=len(retrieved_frames) or 3):
        frames_summary.append(
            {
                "filename": frame.get("filename"),
                "function": frame.get("function"),
                "lineno": frame.get("lineno") or frame.get("lineNo"),
                "context_line": frame.get("context_line"),
                "vars": frame.get("vars"),
            }
        )

    # Sanitized and truncated breadcrumbs
    raw_breadcrumbs = sanitized_event.get("breadcrumbs")
    if isinstance(raw_breadcrumbs, dict):
        breadcrumbs_list = raw_breadcrumbs.get("values") or []
    elif isinstance(raw_breadcrumbs, list):
        breadcrumbs_list = raw_breadcrumbs
    else:
        breadcrumbs_list = []

    compact_breadcrumbs = [
        {
            "category": crumb.get("category"),
            "level": crumb.get("level"),
            "message": crumb.get("message"),
            "data": crumb.get("data"),
        }
        for crumb in breadcrumbs_list
        if isinstance(crumb, dict)
    ]

    code_sections: list[str] = []
    for idx, ctx in enumerate(retrieved_frames, start=1):
        # Defense-in-depth: scrub any hardcoded PII/secrets in source code windows before LLM egress
        safe_snippet = sanitize_text(ctx.snippet_with_line_numbers)
        code_sections.append(
            f"### Frame #{idx}: `{ctx.repo_path}` (function `{ctx.function}`, crashing line {ctx.lineno}, "
            f"showing lines {ctx.window_start}-{ctx.window_end} of {ctx.total_lines})\n"
            f"```python\n{safe_snippet}\n```"
        )

    code_context_markdown = "\n\n".join(code_sections)

    return (
        "## Sanitized Sentry Incident Summary\n"
        f"- **Exception Type:** `{exc_type}`\n"
        f"- **Exception Message:** `{exc_value}`\n"
        f"- **Transaction:** `{transaction}`\n"
        f"- **Environment:** `{environment}`\n"
        f"- **Tags:** `{json.dumps(tags, ensure_ascii=False)}`\n\n"
        "## Sanitized Stack Trace Frames (Deepest / Crash Site First)\n"
        f"```json\n{json.dumps(frames_summary, indent=2, ensure_ascii=False)}\n```\n\n"
        "## Sanitized & Truncated Breadcrumbs\n"
        f"```json\n{json.dumps(compact_breadcrumbs, indent=2, ensure_ascii=False)}\n```\n\n"
        "## Repository Source Code Context Windows\n"
        "*(Line numbers and `>>>` markers are for reference only — omit them in `original_snippet` and `replacement_snippet`.)*\n\n"
        f"{code_context_markdown}\n\n"
        "## Required Deliverable\n"
        "Analyze the root cause and return the structured JSON remediation plan with:\n"
        "1. `pr_title` (Conventional Commit style)\n"
        "2. `rca_summary` (Markdown explanation of the root cause and fix)\n"
        "3. `confidence` (`high`, `medium`, or `low`)\n"
        "4. `patches` (exact verbatim `original_snippet` -> `replacement_snippet` against the target file)\n"
        "5. `unit_test` (new standalone pytest file under `tests/` testing the edge case and happy path)\n"
    )
