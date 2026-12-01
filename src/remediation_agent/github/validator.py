"""Local syntax validators executed prior to committing generated patches."""

import ast
import json

from remediation_agent.github.models import FileChange, SyntaxValidationError


def validate_python_syntax(source_code: str, filename: str = "<patch>") -> None:
    """
    Validate Python source code using `ast.parse`.

    Raises `SyntaxValidationError` if the generated patch contains any syntax error.
    """
    try:
        ast.parse(source_code, filename=filename)
    except SyntaxError as exc:
        raise SyntaxValidationError(
            message=f"Invalid Python syntax in '{filename}' (line {exc.lineno}): {exc.msg}",
            filename=filename,
            lineno=exc.lineno,
            offset=exc.offset,
        ) from exc


def validate_json_syntax(source_code: str, filename: str = "<patch>.json") -> None:
    """Validate JSON file content using `json.loads`."""
    try:
        json.loads(source_code)
    except json.JSONDecodeError as exc:
        raise SyntaxValidationError(
            message=f"Invalid JSON syntax in '{filename}' (line {exc.lineno}): {exc.msg}",
            filename=filename,
            lineno=exc.lineno,
            offset=exc.colno,
        ) from exc


def validate_file_changes(changes: list[FileChange]) -> None:
    """Validate all candidate file changes before creating any branch or commit."""
    if not changes:
        raise SyntaxValidationError(
            message="At least one FileChange is required to deliver a remediation PR.",
            filename="<none>",
        )

    for change in changes:
        normalized_path = change.path.lower()
        if normalized_path.endswith(".py"):
            validate_python_syntax(change.new_content, filename=change.path)
        elif normalized_path.endswith(".json"):
            validate_json_syntax(change.new_content, filename=change.path)
