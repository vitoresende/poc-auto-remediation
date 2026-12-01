# Deterministic US PII & Secrets Sanitizer (Package 2)

## Executive Summary

**What it does:**  
A **100% deterministic, local, zero-LLM sanitization engine** (`< 2ms` per event) that intercepts raw Sentry Event JSON payloads and redacts US Personally Identifiable Information (CCPA/HIPAA), financial records (PCI-DSS/NACHA), and application secrets (SOC2) **before** any error context is sent to an external Large Language Model (LLM). It also collapses noisy log loops and preserves all source-code metadata (`filename`, `function`, `lineno`, `context_line`) required for automated code patching.

**Algorithms Used (Defense-in-Depth Pipeline):**
1. **Recursive Key-Name Denylist & Substring Scrubbing ($O(1)$ Hash Lookup):** Inspects dictionary keys (`frame.vars`, `user`, `request`, `contexts`, `tags`) and HTTP header tuples (`[[k, v]]`) against [`sensitive_fields_config.json`](sensitive_fields_config.json) (Sentry Relay / OWASP pattern).
2. **Quoted Key-Value Literal Scrubbing (Composite DFA Regex):** Automatically masks `"key": "value"` literals embedded inside stack trace `pre_context` / `post_context` source lines or serialized strings.
3. **ISO/IEC 7812-1 Luhn Algorithm (Mod-10 Checksum):** Mathematically validates 13–19 digit Credit/Debit Card PANs (Visa, Mastercard, Amex, Discover) to prevent false positives on ordinary numeric IDs.
4. **NACHA / ABA Routing Transit Checksum Algorithm:** Validates 9-digit US bank routing numbers using the official Federal Reserve weighted modulo-10 formula: $3(d_1+d_4+d_7) + 7(d_2+d_5+d_8) + 1(d_3+d_6+d_9) \equiv 0 \pmod{10}$.
5. **Deterministic Finite Automata (Compiled Regexes with US Gov/RFC Rules):** Enforces Social Security Administration (SSA) rules for `US_SSN`, IRS rules for `US_ITIN` and `EIN`, NANP rules for US phone numbers, RFC 5322/7519 for Emails/JWTs, Cloud Keys (`AKIA...`), and Database Connection URIs.
6. **Run-Length Deduplication & Sliding Window Truncation:** Compresses repetitive polling/loop breadcrumbs (e.g., 35 Fedwire polling logs $\rightarrow$ 1 summary entry) and truncates the trail to the last `max_breadcrumbs` items.

---

## 1. Package Files

| File | Responsibility |
| :--- | :--- |
| [`sensitive_fields_config.json`](sensitive_fields_config.json) | **Declarative rule configuration file.** Lists all protected structural keys, exact field-name masks, substring key rules, value regex patterns, and breadcrumb truncation settings. |
| [`pii_sanitizer.py`](pii_sanitizer.py) | **Core sanitization engine.** Loads and compiles `sensitive_fields_config.json` into `SanitizerConfig` and exposes `sanitize_sentry_event()`, `sanitize_payload()`, and `sanitize_text()`. |
| [`__init__.py`](__init__.py) | Public exports for the `remediation_agent.sanitizer` module. |

---

## 2. Detailed Algorithm Breakdown

### Algorithm 1: Recursive Key-Name Denylist & Substring Matching ($O(1)$ / $O(k)$)
- **Standard / Reference:** Sentry Relay Server-Side Scrubber & OWASP Logging Cheat Sheet.
- **How it works:** Recursively walks every dictionary (`frame.vars`, `user`, `request`, `contexts`, `tags`, `extra`, `breadcrumbs.data`) and HTTP header pair list (`[[key, value], ...]`).
- Normalization strips byte-string wrappers (`b'x-api-key'`), quotes, and converts hyphens to underscores (`x_api_key`).
- Checks `protected_structural_keys` first (`stacktrace`, `frames`, `filename`, `lineno`, `context_line`) so technical metadata required by the LLM is **never** altered.
- Matches against `exact_key_masks` ($O(1)$ hash lookup) and `substring_key_rules`. When matched, the value is replaced immediately regardless of its format (catching arbitrary passwords like `"Admin123"` or 3-digit CVVs like `"842"`).

### Algorithm 2: Quoted Key-Value Source Literal Scrubbing
- **How it works:** Dynamically builds a composite regular expression (`quoted_kv_regex`) from all keys registered in `exact_key_masks` to catch `"key": "value"` or `'key': 'value'` literals appearing inside stack trace `pre_context` / `post_context` lines or serialized strings.

### Algorithm 3: Mathematical Checksum Validation (Luhn Mod-10 & NACHA ABA Routing)
To prevent false positives on arbitrary numbers in logs, numeric financial patterns are verified using industry-standard checksums:
1. **ISO/IEC 7812-1 Luhn Algorithm (`is_valid_luhn`):**
   Validates 13 to 19 digit Credit/Debit Card PANs (Visa, Mastercard, Amex, Discover) by doubling every second digit from the right, subtracting 9 if $>9$, and verifying $\sum \equiv 0 \pmod{10}$.
2. **NACHA / American Bankers Association (ABA) Routing Checksum (`is_valid_aba_routing`):**
   Validates 9-digit US bank routing transit numbers using the official Federal Reserve weighted formula:
   $$3(d_1 + d_4 + d_7) + 7(d_2 + d_5 + d_8) + 1(d_3 + d_6 + d_9) \equiv 0 \pmod{10}$$

### Algorithm 4: Compiled Deterministic Regular Expressions (US Standards & RFCs)
- **US Social Security Number (SSA Rules):** `\b(?!000|666|9\d{2})\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b` (excludes invalid SSA area numbers `000`, `666`, `900-999`, group `00`, and serial `0000`).
- **US Individual Taxpayer Identification Number (IRS ITIN):** `\b9\d{2}-[789]\d-\d{4}\b`.
- **North American Numbering Plan (NANP US Phone):** Matches `+1 (NXX) NXX-XXXX` where area code starts with `[2-9]`.
- **RFC 5322 Email, IPv4, IPv6, IEEE 802 MAC Address, US Street Address & ZIP+4.**
- **RFC 7519 JWT (`eyJ...`), Bearer Tokens, Cloud Keys (`AKIA...`), and Database Connection URIs (`postgresql://user:pass@host/db`).**

### Algorithm 5: Breadcrumb Run-Length Deduplication & Sliding Window Truncation
- Collapses consecutive noisy polling/loop breadcrumbs (e.g., `[Poll #1/35]...` through `[Poll #35/35]...`) into a single summary entry (`[COLLAPSED 35 REDUNDANT POLLING BREADCRUMBS]`).
- Truncates the breadcrumb list to the last `max_breadcrumbs` entries (default `10`) to reduce LLM token consumption while preserving the immediate execution trail before the crash.

### Why Native Deterministic Algorithms vs. Heavy NLP Models?
- **Latency & Footprint:** Executes in **under 2 milliseconds per Sentry event** with zero extra RAM overhead (no 500MB+ spaCy/Transformer weights required).
- **100% Auditability:** Every redaction decision is traceable to a specific rule in [`sensitive_fields_config.json`](sensitive_fields_config.json).
- **Extensibility:** If unstructured free-text NER (e.g., Microsoft Presidio + spaCy `en_core_web_sm`) is ever required in the future, it can be plugged in as an optional post-processor inside `sanitize_text()`.

---

## 3. Execution Order on a Sentry Event (`sanitize_sentry_event`)

```mermaid
flowchart TD
    A["Raw Sentry Event Dict"] --> B["Deep Copy Payload"]
    B --> C["1. Exception & Stacktrace Frames"]
    C --> C1["Preserve filename, function, lineno, context_line"]
    C --> C2["Sanitize frame.vars via Key + Regex + Checksums"]
    C --> C3["Sanitize pre_context & post_context literals"]
    B --> D["2. Breadcrumbs Pipeline"]
    D --> D1["Collapse Repetitive Polling Noise (Run-Length)"]
    D --> D2["Sanitize message & data"]
    D --> D3["Truncate to max_breadcrumbs (Sliding Window)"]
    B --> E["3. Context Blocks (user, request, contexts, tags, extra)"]
    E --> E1["Recursive Key-Name + Header Tuple + Value Regex Scrubbing"]
    C1 & C2 & C3 & D3 & E1 --> F["Sanitized Event Ready for LLM"]
```

---

## 4. How to Add or Modify Sensitive Fields

You can customize the sanitizer in two ways:

### Option A: Edit `sensitive_fields_config.json` (Declarative — No Code Changes)
Open [`sensitive_fields_config.json`](sensitive_fields_config.json):

1. **Add or change an exact field name:**
   Add an entry under `"exact_key_masks"`:
   ```json
   "exact_key_masks": {
     "medicare_beneficiary_id": "[MASKED_HIPAA_MBI]",
     "patient_mrn": "[MASKED_MEDICAL_RECORD]"
   }
   ```
2. **Add a substring rule (matches any variable/header containing the word):**
   Add an entry under `"substring_key_rules"`:
   ```json
   {
     "substrings": ["mrn", "medical_record"],
     "mask": "[MASKED_MEDICAL_RECORD]"
   }
   ```
3. **Add a custom Regex pattern for free-text logs:**
   Add an entry under `"value_regex_rules"`:
   ```json
   {
     "name": "us_medicare_mbi",
     "pattern": "\\b[1-9][AC-HJKMNP-RT-Y][AC-HJKMNP-RT-Y0-9]\\d-?[AC-HJKMNP-RT-Y][AC-HJKMNP-RT-Y0-9]\\d-?[AC-HJKMNP-RT-Y]{2}\\d{2}\\b",
     "replacement": "[MASKED_HIPAA_MBI]",
     "ignore_case": true
   }
   ```

### Option B: Programmatically at Runtime (`SanitizerConfig`)
```python
from remediation_agent.sanitizer import (
    load_sanitizer_config,
    sanitize_sentry_event,
)

custom_cfg = load_sanitizer_config()

# 1. Add or override an exact field mask
custom_cfg.add_sensitive_field("custom_internal_token", "[MASKED_INTERNAL_TOKEN]")

# 2. Add a substring rule
custom_cfg.add_substring_rule(["dea_number"], "[MASKED_DEA_NUMBER]")

# 3. Add a regex rule for unstructured text
custom_cfg.add_regex_rule(
    name="custom_ticket_secret",
    pattern=r"\bSEC-[0-9]{8}\b",
    replacement="[MASKED_TICKET_SECRET]",
)

sanitized_event = sanitize_sentry_event(raw_sentry_event, config=custom_cfg)
```
