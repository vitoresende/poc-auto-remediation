"""
Deterministic Patch Applier & Local Syntax Gate (Package 4).

Applies surgical search-and-replace `CodePatch` blocks returned by Gemini onto
the exact file snapshots fetched from GitHub, attaches the generated pytest file,
and validates every resulting file with Python AST (`ast.parse`).
"""

from remediation_agent.agent.models import (
    CodePatch,
    RemediationAgentError,
    RetrievedFrameContext,
    UnitTestFile,
)
from remediation_agent.github.models import FileChange
from remediation_agent.github.validator import validate_file_changes


def apply_patches_to_snapshots(
    patches: list[CodePatch],
    retrieved_frames: list[RetrievedFrameContext],
    unit_test: UnitTestFile,
) -> list[FileChange]:
    """
    Apply all `CodePatch` snippets onto the retrieved GitHub file snapshots, append
    the generated unit test file, and validate all resulting files via `ast.parse`.
    """
    if not patches:
        raise RemediationAgentError("Gemini remediation plan returned zero code patches.")

    file_contents: dict[str, str] = {}
    for ctx in retrieved_frames:
        file_contents[ctx.repo_path.lstrip("/")] = ctx.full_content

    updated_files: dict[str, str] = {}
    commit_messages: dict[str, list[str]] = {}

    for patch in patches:
        clean_path = patch.path.lstrip("/")
        if clean_path not in file_contents and clean_path not in updated_files:
            raise RemediationAgentError(
                f"Patch targets file '{clean_path}' which was not retrieved from GitHub context."
            )

        current_content = updated_files.get(clean_path, file_contents[clean_path])
        if not patch.original_snippet:
            raise RemediationAgentError(
                f"Patch for '{clean_path}' has an empty `original_snippet`."
            )

        occurrences = current_content.count(patch.original_snippet)
        if occurrences == 0:
            raise RemediationAgentError(
                f"Patch `original_snippet` was not found verbatim in '{clean_path}'."
            )
        if occurrences > 1:
            raise RemediationAgentError(
                f"Patch `original_snippet` matched {occurrences} locations in '{clean_path}'; "
                "expected a single unique match."
            )

        updated_files[clean_path] = current_content.replace(
            patch.original_snippet,
            patch.replacement_snippet,
            1,
        )
        commit_messages.setdefault(clean_path, []).append(patch.commit_message.strip())

    changes: list[FileChange] = []
    for path, new_content in updated_files.items():
        combined_message = "; ".join(msg for msg in commit_messages[path] if msg) or (
            f"fix: apply automated remediation patch to {path}"
        )
        changes.append(
            FileChange(
                path=path,
                new_content=new_content,
                commit_message=combined_message,
            )
        )

    test_path = unit_test.path.lstrip("/")
    if not test_path.startswith("tests/") or not test_path.endswith(".py"):
        raise RemediationAgentError(
            f"Generated unit test path '{test_path}' must be a Python file under 'tests/'."
        )

    changes.append(
        FileChange(
            path=test_path,
            new_content=unit_test.content,
            commit_message=unit_test.commit_message.strip()
            or f"test: add automated regression test {test_path}",
        )
    )

    # Guarantee 100% syntactic validity before handing off to Package 3 (GitHub Delivery Engine)
    validate_file_changes(changes)
    return changes
