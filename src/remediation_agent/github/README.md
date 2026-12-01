# GitHub Delivery & Context Retrieval Engine (Package 3)

## Executive Summary

**What it does:**  
Provides a lightweight, deterministic **GitHub REST API v3 client** (`httpx`) responsible for two core stages of the Auto-Remediation pipeline:
1. **Repository Context Retrieval (Read):** Fetches target source files from the base branch (`main`) and extracts a bounded **50–100 line window** around the crashing stack frame line (`>>>` marker) to minimize LLM token usage.
2. **Safe Remediation Delivery (Write):** Validates Python (`ast.parse`) and JSON syntax **locally before making any GitHub mutation**, creates a standardized branch (`fix/sentry-issue-<id>`), commits patches + unit tests, and opens a traceable **Pull Request** with mandatory **Human-in-the-Loop** review banners.

**Safety & Reliability Mechanisms:**
- **Fail-Fast AST Syntax Validation (`validator.py`):** Rejects syntactically broken patches via `ast.parse` before any branch is created on GitHub.
- **Dry-Run Support (`dry_run=True`):** Runs syntax validation and generates the full PR preview without mutating the remote repository.
- **Upsert Semantics (`upsert_file`):** Automatically resolves existing blob SHAs on the target branch so the same API cleanly updates existing source files and creates new unit test files.
- **Human-in-the-Loop Traceability:** Every Pull Request includes a `[!WARNING]` review banner, Sentry issue reference, Root Cause Analysis (RCA), list of changed files, and a reviewer checklist.

---

## 1. Package Files

| File | Responsibility |
| :--- | :--- |
| [`models.py`](models.py) | Configuration (`GitHubConfig`), data structures (`FileSnapshot`, `CodeContextWindow`, `FileChange`, `PullRequestRequest`, `PullRequestResult`), and custom exceptions. |
| [`validator.py`](validator.py) | Local Python AST (`ast.parse`) and JSON syntax validators executed prior to commits. |
| [`client.py`](client.py) | `GitHubClient` REST API implementation, branch naming (`build_fix_branch_name`), and PR body templating (`format_remediation_pr_body`). |
| [`__init__.py`](__init__.py) | Public exports for `remediation_agent.github`. |

---

## 2. Configuration

Set the following variables in `.env` (using a Fine-Grained Personal Access Token with `Contents: Read and write` and `Pull requests: Read and write` scoped to the target repo):

```dotenv
GITHUB_TOKEN="github_pat_..."
GITHUB_REPOSITORY="vitoresende/poc-auto-remediation"
GITHUB_BASE_BRANCH="main"
```

---

## 3. Usage Examples

### 3.1. Read Source Code Context Window (Read-Only Smoke Test)
```bash
poetry run python -c '
from remediation_agent.github import GitHubClient

with GitHubClient() as gh:
    ctx = gh.get_code_context_window(
        path="src/dummy_app/services/checkout_service.py",
        target_line=60,
        lines_before=15,
        lines_after=15,
    )
    print(f"File: {ctx.path} (lines {ctx.start_line}-{ctx.end_line} of {ctx.total_lines})")
    print(ctx.snippet_with_line_numbers)
'
```

### 3.2. Deliver a Remediation Pull Request (Supports `dry_run=True`)
```python
from remediation_agent.github import FileChange, GitHubClient, PullRequestRequest

request = PullRequestRequest(
    issue_id="SENTRY-1042",
    sentry_issue_url="https://sentry.io/organizations/demo/issues/1042/",
    title="fix(checkout): guard against NoneType promotional discount",
    exception_type="TypeError",
    exception_value="'NoneType' object is not subscriptable",
    rca_summary="When `discount` is `None`, indexing `discount_block['percentage']` raises TypeError.",
    changes=[
        FileChange(
            path="src/dummy_app/services/checkout_service.py",
            new_content=fixed_source_code,
            commit_message="fix(checkout): handle None discount safely",
        ),
    ],
)

with GitHubClient() as gh:
    result = gh.deliver_remediation_pr(request, dry_run=False)
    print(result.pr_url)
```
