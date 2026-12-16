"""
Repository Context Retrieval (Package 4.2).

Extracts `in_app` stack trace frames from a sanitized Sentry event, resolves their
repository-relative paths, and fetches bounded 50-100 line code windows from GitHub
while caching file fetches to minimize API calls and LLM tokens.
"""

from typing import Any

from remediation_agent.agent.models import RemediationAgentError, RetrievedFrameContext
from remediation_agent.github.client import GitHubClient
from remediation_agent.github.models import FileSnapshot, GitHubClientError


def extract_exception_summary(sanitized_event: dict[str, Any]) -> tuple[str, str]:
    """Return `(exception_type, exception_value)` from a sanitized Sentry event."""
    exc_values = (sanitized_event.get("exception") or {}).get("values") or []
    if not exc_values or not isinstance(exc_values, list):
        return ("UnknownException", str(sanitized_event.get("message") or ""))
    primary = exc_values[-1]
    return (
        str(primary.get("type") or "UnknownException"),
        str(primary.get("value") or ""),
    )


def _is_in_app_frame(frame: dict[str, Any]) -> bool:
    """Support both Sentry SDK `in_app` and Sentry REST API camelCase `inApp` keys."""
    return frame.get("in_app") is True or frame.get("inApp") is True


def _get_frame_lineno(frame: dict[str, Any]) -> int:
    """Support both Sentry SDK `lineno` and Sentry REST API camelCase `lineNo` keys."""
    raw = frame.get("lineno")
    if raw is None:
        raw = frame.get("lineNo")
    return int(raw or 1)


def extract_in_app_frames(
    sanitized_event: dict[str, Any],
    max_frames: int = 3,
) -> list[dict[str, Any]]:
    """
    Extract up to `max_frames` `in_app` stack frames, ordered from deepest (crash site)
    to shallowest caller so multi-level call stacks are prioritized correctly.
    """
    exc_values = (sanitized_event.get("exception") or {}).get("values") or []
    if not exc_values or not isinstance(exc_values, list):
        return []

    primary_exc = exc_values[-1]
    frames = (primary_exc.get("stacktrace") or {}).get("frames") or []
    if not isinstance(frames, list):
        return []

    in_app_frames = [
        frame
        for frame in frames
        if isinstance(frame, dict) and _is_in_app_frame(frame) and frame.get("filename")
    ]
    if not in_app_frames:
        in_app_frames = [
            frame for frame in frames if isinstance(frame, dict) and frame.get("filename")
        ]

    # Sentry orders frames oldest -> newest (crash site is last). Reverse so crash site is first.
    deepest_first = list(reversed(in_app_frames))
    return deepest_first[: max(1, max_frames)]


def resolve_repo_path(
    frame: dict[str, Any],
    source_root_prefix: str = "src",
) -> str:
    """
    Map a Sentry stack frame's `abs_path` or `filename` to a repository-relative path.

    Examples:
    - `abs_path="/.../poc-auto-remediation/src/dummy_app/services/checkout_service.py"`
      -> `"src/dummy_app/services/checkout_service.py"`
    - `filename="dummy_app/services/checkout_service.py"`
      -> `"src/dummy_app/services/checkout_service.py"`
    """
    abs_path = str(frame.get("abs_path") or frame.get("absPath") or "").replace("\\", "/")
    filename = str(frame.get("filename") or "").replace("\\", "/").lstrip("/")
    prefix = source_root_prefix.strip("/")

    if prefix and f"/{prefix}/" in abs_path:
        _, suffix = abs_path.rsplit(f"/{prefix}/", 1)
        return f"{prefix}/{suffix}"

    if filename.startswith(f"{prefix}/") or not prefix:
        return filename

    if filename.startswith("tests/"):
        return filename

    return f"{prefix}/{filename}"


def _format_window_from_snapshot(
    snapshot: FileSnapshot,
    target_line: int,
    lines_before: int,
    lines_after: int,
) -> tuple[int, int, int, str]:
    """Slice a bounded line window from an already-fetched `FileSnapshot`."""
    all_lines = snapshot.content.splitlines()
    total_lines = len(all_lines)
    if total_lines == 0:
        return (1, 0, 0, "")

    clamped_target = max(1, min(target_line, total_lines))
    start_line = max(1, clamped_target - max(0, lines_before))
    end_line = min(total_lines, clamped_target + max(0, lines_after))

    formatted_lines: list[str] = []
    for line_no in range(start_line, end_line + 1):
        marker = ">>>" if line_no == clamped_target else "   "
        formatted_lines.append(f"{marker} {line_no:4d} | {all_lines[line_no - 1]}")

    return (start_line, end_line, total_lines, "\n".join(formatted_lines))


def retrieve_repo_context(
    sanitized_event: dict[str, Any],
    github_client: GitHubClient,
    lines_before: int = 35,
    lines_after: int = 35,
    max_frames: int = 3,
    source_root_prefix: str = "src",
    ref: str | None = None,
) -> list[RetrievedFrameContext]:
    """
    Fetch bounded 50-100 line code windows from GitHub for the deepest `in_app` frames
    of a sanitized Sentry event. Caches file snapshots per `repo_path` to avoid
    duplicate GitHub API calls on multi-frame stacks within the same file.
    """
    frames = extract_in_app_frames(sanitized_event, max_frames=max_frames)
    if not frames:
        raise RemediationAgentError(
            "No stack trace frames found in the Sentry event for context retrieval."
        )

    snapshot_cache: dict[str, FileSnapshot] = {}
    retrieved: list[RetrievedFrameContext] = []
    seen_locations: set[tuple[str, int]] = set()

    for frame in frames:
        repo_path = resolve_repo_path(frame, source_root_prefix=source_root_prefix)
        lineno = _get_frame_lineno(frame)
        function_name = str(frame.get("function") or "<module>")

        if (repo_path, lineno) in seen_locations:
            continue
        seen_locations.add((repo_path, lineno))

        if repo_path not in snapshot_cache:
            try:
                snapshot_cache[repo_path] = github_client.get_file(path=repo_path, ref=ref)
            except GitHubClientError as exc:
                # Fallback: try raw filename without prefix if prefixed lookup 404s
                raw_filename = str(frame.get("filename") or "").lstrip("/")
                if exc.status_code == 404 and raw_filename and raw_filename != repo_path:
                    snapshot_cache[raw_filename] = github_client.get_file(
                        path=raw_filename, ref=ref
                    )
                    repo_path = raw_filename
                else:
                    raise RemediationAgentError(
                        f"Failed to retrieve source context for '{repo_path}' from GitHub: {exc}"
                    ) from exc

        snapshot = snapshot_cache[repo_path]
        start_line, end_line, total_lines, snippet = _format_window_from_snapshot(
            snapshot=snapshot,
            target_line=lineno,
            lines_before=lines_before,
            lines_after=lines_after,
        )

        retrieved.append(
            RetrievedFrameContext(
                repo_path=repo_path,
                function=function_name,
                lineno=lineno,
                window_start=start_line,
                window_end=end_line,
                total_lines=total_lines,
                snippet_with_line_numbers=snippet,
                full_content=snapshot.content,
            )
        )

    return retrieved
