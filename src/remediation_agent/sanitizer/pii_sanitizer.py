"""
Deterministic PII Sanitizer Engine for Sentry Event Payloads (Package 2).

Loads field rules and regular expressions from `sensitive_fields_config.json`
and executes 100% locally and deterministically (Zero LLM calls) to redact
US-focused Personally Identifiable Information (PII), financial records
(PCI-DSS / NACHA), and application secrets (SOC2) before sending context to an LLM.
"""

import copy
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "sensitive_fields_config.json"


# ==============================================================================
# 1. Mathematical Checksum Validators (ISO/IEC 7812 Luhn & NACHA ABA Routing)
# ==============================================================================


def is_valid_luhn(digits_only: str) -> bool:
    """Validate a 13-19 digit string using the ISO/IEC 7812 Luhn Mod-10 algorithm."""
    if not digits_only.isdigit() or not (13 <= len(digits_only) <= 19):
        return False
    total = 0
    reverse_digits = digits_only[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def is_valid_aba_routing(routing: str) -> bool:
    """Validate a 9-digit US ABA routing transit number using the NACHA checksum formula."""
    if not routing.isdigit() or len(routing) != 9:
        return False
    d = [int(ch) for ch in routing]
    checksum = (
        3 * (d[0] + d[3] + d[6])
        + 7 * (d[1] + d[4] + d[7])
        + 1 * (d[2] + d[5] + d[8])
    )
    return checksum != 0 and checksum % 10 == 0


# ==============================================================================
# 2. Declarative Configuration Loader & Dynamic Rule Registry
# ==============================================================================


@dataclass
class CompiledRegexRule:
    """Compiled regular expression rule for unstructured value scrubbing."""

    name: str
    regex: re.Pattern[str]
    replacement: str
    validator: str | None = None


@dataclass
class SanitizerConfig:
    """
    Holds all sensitive field mappings, substring rules, and compiled regex patterns
    loaded from `sensitive_fields_config.json`. Supports runtime additions/updates.
    """

    protected_structural_keys: set[str] = field(default_factory=set)
    exact_key_masks: dict[str, str] = field(default_factory=dict)
    substring_key_rules: list[tuple[tuple[str, ...], str]] = field(default_factory=list)
    value_regex_rules: list[CompiledRegexRule] = field(default_factory=list)
    max_breadcrumbs: int = 10
    collapse_polling_noise: bool = True
    polling_noise_category_substring: str = "polling.noise"
    polling_noise_regex: re.Pattern[str] = field(
        default_factory=lambda: re.compile(r"^\[Poll\s+#\d+/\d+\]", re.IGNORECASE)
    )
    quoted_kv_regex: re.Pattern[str] | None = None

    def rebuild_quoted_kv_regex(self) -> None:
        """Recompile the quoted 'key': 'value' regex whenever `exact_key_masks` changes."""
        if not self.exact_key_masks:
            self.quoted_kv_regex = None
            return
        escaped_keys = "|".join(
            re.escape(k) for k in sorted(self.exact_key_masks.keys(), key=len, reverse=True)
        )
        self.quoted_kv_regex = re.compile(
            rf"(?P<key_part>['\"](?P<key>{escaped_keys})['\"]\s*[:=]\s*['\"])"
            r"(?P<val>[^'\"]+)"
            r"(?P<close_quote>['\"])",
            re.IGNORECASE,
        )

    def add_sensitive_field(self, field_name: str, mask_placeholder: str) -> None:
        """Add or update an exact field name mapping at runtime."""
        normalized = field_name.strip().lower().replace("-", "_")
        self.exact_key_masks[normalized] = mask_placeholder
        self.rebuild_quoted_kv_regex()

    def add_substring_rule(self, substrings: list[str], mask_placeholder: str) -> None:
        """Add a substring key rule at runtime."""
        normalized_tuple = tuple(s.strip().lower().replace("-", "_") for s in substrings)
        self.substring_key_rules.append((normalized_tuple, mask_placeholder))

    def add_regex_rule(
        self,
        name: str,
        pattern: str,
        replacement: str,
        ignore_case: bool = False,
        validator: str | None = None,
    ) -> None:
        """Add a value regex rule at runtime."""
        flags = re.IGNORECASE if ignore_case else 0
        self.value_regex_rules.append(
            CompiledRegexRule(
                name=name,
                regex=re.compile(pattern, flags),
                replacement=replacement,
                validator=validator,
            )
        )


def load_sanitizer_config(config_path: Path | str = DEFAULT_CONFIG_PATH) -> SanitizerConfig:
    """Load and compile `SanitizerConfig` from a JSON configuration file."""
    path = Path(config_path)
    raw = json.loads(path.read_text(encoding="utf-8"))

    breadcrumb_cfg = raw.get("breadcrumb_settings", {})
    protected_keys = {str(k).lower().replace("-", "_") for k in raw.get("protected_structural_keys", [])}
    exact_masks = {
        str(k).lower().replace("-", "_"): str(v)
        for k, v in raw.get("exact_key_masks", {}).items()
    }

    substring_rules: list[tuple[tuple[str, ...], str]] = []
    for item in raw.get("substring_key_rules", []):
        subs = tuple(str(s).lower().replace("-", "_") for s in item.get("substrings", []))
        mask = str(item.get("mask", "[MASKED_SECRET]"))
        if subs:
            substring_rules.append((subs, mask))

    compiled_regex_rules: list[CompiledRegexRule] = []
    for rule in raw.get("value_regex_rules", []):
        flags = re.IGNORECASE if rule.get("ignore_case", False) else 0
        compiled_regex_rules.append(
            CompiledRegexRule(
                name=str(rule["name"]),
                regex=re.compile(str(rule["pattern"]), flags),
                replacement=str(rule["replacement"]),
                validator=rule.get("validator"),
            )
        )

    cfg = SanitizerConfig(
        protected_structural_keys=protected_keys,
        exact_key_masks=exact_masks,
        substring_key_rules=substring_rules,
        value_regex_rules=compiled_regex_rules,
        max_breadcrumbs=int(breadcrumb_cfg.get("max_breadcrumbs", 10)),
        collapse_polling_noise=bool(breadcrumb_cfg.get("collapse_polling_noise", True)),
        polling_noise_category_substring=str(
            breadcrumb_cfg.get("polling_noise_category_substring", "polling.noise")
        ),
        polling_noise_regex=re.compile(
            str(breadcrumb_cfg.get("polling_noise_regex", r"^\[Poll\s+#\d+/\d+\]")),
            re.IGNORECASE,
        ),
    )
    cfg.rebuild_quoted_kv_regex()
    return cfg


default_sanitizer_config = load_sanitizer_config()


# ==============================================================================
# 3. Core Sanitization Pipeline Functions
# ==============================================================================


def _normalize_key(raw_key: str) -> str:
    """Normalize dictionary/header keys (including byte-repr keys like \"b'x-api-key'\")."""
    cleaned = raw_key.strip()
    if cleaned.startswith(("b'", 'b"')) and cleaned.endswith(("'", '"')):
        cleaned = cleaned[2:-1]
    cleaned = cleaned.strip("'\"")
    return cleaned.lower().replace("-", "_")


def _get_mask_for_key(norm_k: str, cfg: SanitizerConfig) -> str | None:
    """Return the deterministic mask placeholder if `norm_k` matches exact or substring rules."""
    if norm_k in cfg.protected_structural_keys:
        return None
    if norm_k in cfg.exact_key_masks:
        return cfg.exact_key_masks[norm_k]
    for substrings, mask in cfg.substring_key_rules:
        if any(sub in norm_k for sub in substrings):
            return mask
    return None


def _apply_validated_regex(
    rule: CompiledRegexRule,
    text: str,
) -> str:
    """Apply a compiled regex rule, optionally running mathematical checksum validation."""
    if rule.validator == "luhn_or_formatted":
        def _luhn_replacer(match: re.Match[str]) -> str:
            candidate = match.group(0)
            digits = re.sub(r"[\s\-]", "", candidate)
            if "-" in candidate or " " in candidate or is_valid_luhn(digits):
                return rule.replacement
            return candidate

        return rule.regex.sub(_luhn_replacer, text)

    if rule.validator == "aba_routing":
        def _aba_replacer(match: re.Match[str]) -> str:
            candidate = match.group(0)
            if is_valid_aba_routing(candidate):
                return rule.replacement
            return candidate

        return rule.regex.sub(_aba_replacer, text)

    return rule.regex.sub(rule.replacement, text)


def sanitize_text(
    text: str,
    config: SanitizerConfig | None = None,
) -> str:
    """
    Deterministically scrub US PII, financial records, and secrets from an arbitrary string.
    """
    if not text:
        return text

    cfg = config or default_sanitizer_config
    result = text

    if cfg.quoted_kv_regex is not None:
        def _replace_quoted_kv(match: re.Match[str]) -> str:
            raw_key = match.group("key").lower().replace("-", "_")
            mask = cfg.exact_key_masks.get(raw_key, "[MASKED_SECRET]")
            return f"{match.group('key_part')}{mask}{match.group('close_quote')}"

        result = cfg.quoted_kv_regex.sub(_replace_quoted_kv, result)

    for rule in cfg.value_regex_rules:
        result = _apply_validated_regex(rule, result)

    return result


def _is_header_pair_list(value: list[Any]) -> bool:
    """Detect Sentry's list-of-pairs header representation: [[k, v], [k, v], ...]."""
    if not value:
        return False
    return all(
        isinstance(item, (list, tuple))
        and len(item) == 2
        and isinstance(item[0], str)
        for item in value
    )


def sanitize_payload(
    data: Any,
    parent_key: str = "",
    config: SanitizerConfig | None = None,
) -> Any:
    """
    Recursively traverse and sanitize dictionaries, lists, header tuples, and strings.
    """
    cfg = config or default_sanitizer_config

    if data is None or isinstance(data, (bool, int, float)):
        return data

    if isinstance(data, str):
        return sanitize_text(data, config=cfg)

    if isinstance(data, list):
        if _is_header_pair_list(data):
            sanitized_pairs: list[list[Any]] = []
            for raw_k, raw_v in data:
                norm_k = _normalize_key(raw_k)
                key_mask = _get_mask_for_key(norm_k, cfg)
                if key_mask is not None:
                    sanitized_pairs.append([raw_k, key_mask])
                else:
                    sanitized_pairs.append(
                        [raw_k, sanitize_payload(raw_v, parent_key=norm_k, config=cfg)]
                    )
            return sanitized_pairs

        return [sanitize_payload(item, parent_key=parent_key, config=cfg) for item in data]

    if isinstance(data, dict):
        sanitized_dict: dict[str, Any] = {}
        for k, v in data.items():
            norm_k = _normalize_key(str(k))
            key_mask = _get_mask_for_key(norm_k, cfg)
            if key_mask is not None:
                sanitized_dict[k] = key_mask
            else:
                sanitized_dict[k] = sanitize_payload(v, parent_key=norm_k, config=cfg)
        return sanitized_dict

    return sanitize_text(str(data), config=cfg)


def _sanitize_stacktrace_frames(
    frames: list[dict[str, Any]],
    cfg: SanitizerConfig,
) -> list[dict[str, Any]]:
    """
    Sanitize local frame variables (`vars`) and literal PII in pre/post context lines
    without corrupting file paths, line numbers, function names, or `context_line`.
    """
    cleaned_frames: list[dict[str, Any]] = []
    for frame in frames:
        frame_copy = dict(frame)
        if "vars" in frame_copy and frame_copy["vars"] is not None:
            frame_copy["vars"] = sanitize_payload(
                frame_copy["vars"], parent_key="vars", config=cfg
            )

        if isinstance(frame_copy.get("pre_context"), list):
            frame_copy["pre_context"] = [
                sanitize_text(line, config=cfg) if isinstance(line, str) else line
                for line in frame_copy["pre_context"]
            ]

        if isinstance(frame_copy.get("post_context"), list):
            frame_copy["post_context"] = [
                sanitize_text(line, config=cfg) if isinstance(line, str) else line
                for line in frame_copy["post_context"]
            ]

        if isinstance(frame_copy.get("context"), list):
            frame_copy["context"] = [
                [pair[0], sanitize_text(pair[1], config=cfg)]
                if isinstance(pair, (list, tuple)) and len(pair) == 2 and isinstance(pair[1], str)
                else pair
                for pair in frame_copy["context"]
            ]

        cleaned_frames.append(frame_copy)
    return cleaned_frames


def _sanitize_and_truncate_breadcrumbs(
    breadcrumbs_block: dict[str, Any] | list[Any],
    max_breadcrumbs: int,
    cfg: SanitizerConfig,
) -> dict[str, Any] | list[Any]:
    """
    Collapse repetitive polling/loop breadcrumbs, sanitize all messages and data,
    and truncate the breadcrumb trail to the most recent `max_breadcrumbs` entries.
    """
    is_dict_wrapper = isinstance(breadcrumbs_block, dict)
    raw_items: list[dict[str, Any]] = (
        breadcrumbs_block.get("values", [])
        if is_dict_wrapper
        else breadcrumbs_block  # type: ignore[assignment]
    )

    if not isinstance(raw_items, list):
        return breadcrumbs_block

    deduplicated: list[dict[str, Any]] = []
    collapsed_polling_count = 0
    last_polling_item: dict[str, Any] | None = None

    for item in raw_items:
        if not isinstance(item, dict):
            continue
        category = str(item.get("category") or "")
        message = str(item.get("message") or "")

        is_polling_noise = cfg.collapse_polling_noise and (
            cfg.polling_noise_category_substring in category
            or bool(cfg.polling_noise_regex.match(message))
        )
        if is_polling_noise:
            collapsed_polling_count += 1
            last_polling_item = item
            continue

        if collapsed_polling_count > 0 and last_polling_item is not None:
            summary_crumb = dict(last_polling_item)
            summary_crumb["message"] = (
                f"[COLLAPSED {collapsed_polling_count} REDUNDANT POLLING BREADCRUMBS] "
                f"{sanitize_text(str(last_polling_item.get('message', '')), config=cfg)}"
            )
            summary_crumb["data"] = sanitize_payload(last_polling_item.get("data"), config=cfg)
            deduplicated.append(summary_crumb)
            collapsed_polling_count = 0
            last_polling_item = None

        cleaned_item = dict(item)
        if "message" in cleaned_item and isinstance(cleaned_item["message"], str):
            cleaned_item["message"] = sanitize_text(cleaned_item["message"], config=cfg)
        if "data" in cleaned_item and cleaned_item["data"] is not None:
            cleaned_item["data"] = sanitize_payload(cleaned_item["data"], config=cfg)
        deduplicated.append(cleaned_item)

    if collapsed_polling_count > 0 and last_polling_item is not None:
        summary_crumb = dict(last_polling_item)
        summary_crumb["message"] = (
            f"[COLLAPSED {collapsed_polling_count} REDUNDANT POLLING BREADCRUMBS] "
            f"{sanitize_text(str(last_polling_item.get('message', '')), config=cfg)}"
        )
        summary_crumb["data"] = sanitize_payload(last_polling_item.get("data"), config=cfg)
        deduplicated.append(summary_crumb)

    truncated = deduplicated[-max_breadcrumbs:] if max_breadcrumbs > 0 else deduplicated

    if is_dict_wrapper:
        updated_block = dict(breadcrumbs_block)  # type: ignore[arg-type]
        updated_block["values"] = truncated
        return updated_block
    return truncated


def sanitize_sentry_event(
    event: dict[str, Any],
    max_breadcrumbs: int | None = None,
    config: SanitizerConfig | None = None,
) -> dict[str, Any]:
    """
    Primary Package 2 entry point: takes a raw Sentry Event JSON dictionary and returns
    a deep-copied, deterministically sanitized payload safe to send to an external LLM.
    """
    cfg = config or default_sanitizer_config
    effective_max_breadcrumbs = (
        max_breadcrumbs if max_breadcrumbs is not None else cfg.max_breadcrumbs
    )
    sanitized = copy.deepcopy(event)

    # 1. Sanitize Exception values & Stacktrace frames
    exception_block = sanitized.get("exception")
    if isinstance(exception_block, dict) and isinstance(exception_block.get("values"), list):
        for exc_val in exception_block["values"]:
            if not isinstance(exc_val, dict):
                continue
            if isinstance(exc_val.get("value"), str):
                exc_val["value"] = sanitize_text(exc_val["value"], config=cfg)
            stacktrace = exc_val.get("stacktrace")
            if isinstance(stacktrace, dict) and isinstance(stacktrace.get("frames"), list):
                stacktrace["frames"] = _sanitize_stacktrace_frames(
                    stacktrace["frames"], cfg=cfg
                )

    # 2. Sanitize and truncate Breadcrumbs
    if "breadcrumbs" in sanitized and sanitized["breadcrumbs"] is not None:
        sanitized["breadcrumbs"] = _sanitize_and_truncate_breadcrumbs(
            sanitized["breadcrumbs"],
            max_breadcrumbs=effective_max_breadcrumbs,
            cfg=cfg,
        )

    # 3. Sanitize User, Request, Contexts, Tags, and Extra blocks
    for section_key in ("user", "request", "contexts", "tags", "extra"):
        if section_key in sanitized and sanitized[section_key] is not None:
            sanitized[section_key] = sanitize_payload(
                sanitized[section_key],
                parent_key=section_key,
                config=cfg,
            )

    return sanitized
