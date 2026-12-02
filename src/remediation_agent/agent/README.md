# Gemini Auto-Remediation Agent & Context Retrieval (Package 4)

## Executive Summary

**What it does:**  
Analyzes a Sentry production error and produces a **validated, PR-ready code remediation** powered exclusively by the official **Google Gemini SDK (`google-genai`)** with strict Pydantic Structured Outputs (`RemediationPlan`).

**Core Pipeline & Safeguards:**
1. **Mandatory PII Egress Guardrail (Package 2):** Unconditionally runs `sanitize_sentry_event()` locally (`< 2ms`, zero LLM) before constructing any prompt so raw US PII or secrets can never leave your environment.
2. **Bounded Repository Context Retrieval (Package 4.2):** Extracts the deepest `in_app` stack trace frames (up to `max_frames=3`), maps them to repository paths (`src/...`), and fetches cached **~70-line windows** around each failing line from GitHub (`Package 3`) to minimize token consumption.
3. **Structured JSON Output via `google-genai` (Package 4.1):** Calls `gemini-3-flash-preview` (configurable via `GEMINI_MODEL`) enforcing the `RemediationPlan` schema:
   - `pr_title` (Conventional Commit PR title)
   - `rca_summary` (Markdown Root Cause Analysis)
   - `confidence` (`high` / `medium` / `low`)
   - `patches` (verbatim surgical search-and-replace blocks)
   - `unit_test` (standalone `pytest` regression test under `tests/`)
4. **Deterministic Patch Application & AST Gate:** Verifies each `original_snippet` matches uniquely in the target file, enforces `tests/*.py` scoping for generated tests, and runs Python `ast.parse` on every file before handing off to `GitHubClient.deliver_remediation_pr()`.

---

## 1. Package Files

| File | Responsibility |
| :--- | :--- |
| [`models.py`](models.py) | `AgentConfig`, Gemini structured output schemas (`RemediationPlan`, `CodePatch`, `UnitTestFile`), `TokenUsage`, and `RemediationOutput`. |
| [`context_retriever.py`](context_retriever.py) | Extracts `in_app` frames, resolves repo paths, and fetches bounded 50–100 line windows from GitHub with per-file caching. |
| [`prompt_builder.py`](prompt_builder.py) | System instructions and token-efficient Markdown prompt builder strictly from sanitized event payloads. |
| [`patch_applier.py`](patch_applier.py) | Applies verbatim search-and-replace edits onto file snapshots and enforces `ast.parse` syntactic validation. |
| [`resolver.py`](resolver.py) | `GeminiRemediationAgent` orchestrator (`resolve_event()` and `to_pull_request_request()`). |

---

## 2. Configuration

Add your Google AI Studio key to `.env`:

```dotenv
GEMINI_API_KEY="AIza..."
GEMINI_MODEL="gemini-3-flash-preview"
```

---

## 3. Running a Local Evaluation (Package 4.3 — Dry Run Against a Real Fixture)

Test the complete **Package 2 (Sanitizer) → Package 3 (GitHub Context) → Package 4 (Gemini RCA + Patch + Unit Test)** flow against any fixture in `fixtures/` without mutating GitHub (`dry_run=True`):

```bash
cd /home/vresende/Documents/vitoresende-dev/poc-auto-remediation
poetry run python -c '
import json
from pathlib import Path
from remediation_agent.agent import GeminiRemediationAgent
from remediation_agent.github import GitHubClient

raw_event = json.loads(Path("fixtures/sentry_discount_none_bug.json").read_text())

with GitHubClient() as gh:
    agent = GeminiRemediationAgent()
    output = agent.resolve_event(
        sentry_event=raw_event,
        github_client=gh,
        issue_id="SENTRY-DEMO-1",
    )
    pr_request = agent.to_pull_request_request(output)
    preview = gh.deliver_remediation_pr(pr_request, dry_run=True)

print("Branch:", preview.branch_name)
print("PR Title:", preview.pr_title)
print("Files:", preview.committed_files)
print("Tokens:", output.token_usage.model_dump())
print("Elapsed (ms):", output.elapsed_ms)
print("\n--- PR BODY PREVIEW ---\n")
print(preview.pr_body)
'
```

*(Change `dry_run=False` when you want it to actually create the branch and open a real Pull Request on GitHub!)*
