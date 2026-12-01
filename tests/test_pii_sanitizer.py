"""
Automated Redaction Test Suite for Package 2 (Deterministic US PII Sanitizer).

Verifies that 0% of injected US PII, PCI-DSS financial fields, or SOC2 secrets
remain in the sanitized Sentry event payload while preserving stack trace structure.
"""

import json

from fastapi.testclient import TestClient

from dummy_app.config import settings
from dummy_app.main import app
from dummy_app.sentry_setup import init_sentry
from remediation_agent.sanitizer.pii_sanitizer import (
    DEFAULT_CONFIG_PATH,
    is_valid_aba_routing,
    is_valid_luhn,
    load_sanitizer_config,
    sanitize_payload,
    sanitize_sentry_event,
    sanitize_text,
)

init_sentry(custom_dsn="")
client = TestClient(app)

FORBIDDEN_RAW_US_PII_VALUES = [
    # US Government & Tax IDs
    "412-88-9012",
    "521-44-7789",
    "319-55-8821",
    "689-12-3341",
    "912-70-1234",
    "945-78-5512",
    "12-3456789",
    "98-7654321",
    "D1234567",
    "A12345678",
    # Financial & Banking (PCI-DSS & ACH)
    "4532-7788-9900-1234",
    "5412-3344-5566-7890",
    "3782-822463-10005",
    "4111-2222-3333-4444",
    "021000021",
    "121000358",
    "889900112233",
    "445566778899",
    "US64SVBKUS6S3300958879",
    "CHASUS33",
    # Personal, Contact & Location (CCPA / HIPAA)
    "Jane Marie Doe",
    "JANE M DOE",
    "Charles Edward Miller",
    "Anna Elizabeth Costa",
    "ANNA E COSTA",
    "Robert Alexander Vance",
    "04/23/1988",
    "11/15/1991",
    "jane.doe@enterprise.io",
    "charles.miller@payments.example.com",
    "anna.costa@fintech.io",
    "robert.vance@corporate.example.com",
    "+1 (415) 555-0198",
    "+1 (212) 555-0147",
    "+1 (312) 555-0192",
    "742 Evergreen Terrace",
    "1600 Amphitheatre Parkway",
    "78701-1234",
    "94043-1351",
    # Credentials, Auth & Cloud Secrets (SOC2)
    "SuperSecretPassword!2026#Prod",
    "ProdDbPass99!",
    "api_secret_mock_99aabbccddeeff001122334455",
    "api_key_mock_51NzPiiSecretKey987654321",
    "AKIA_MOCK_IOSFODNN7EXAMPLE",
    "sess_live_998877665544332211",
    "tok_live_9988776655",
    "dummysignature998877",
    "secretTokenSignature12345",
    # Network & Device Identifiers
    "73.162.88.41",
    "198.51.100.42",
    "203.0.113.105",
    "2001:0db8:85a3:0000:0000:8a2e:0370:7334",
    "00:1B:44:11:3A:B7",
    "dev_ios_99887766-5544-3322-1100",
]


def test_checksum_validators_luhn_and_aba() -> None:
    assert is_valid_luhn("4111111111111111") is True
    assert is_valid_luhn("4111111111111112") is False
    assert is_valid_aba_routing("021000021") is True
    assert is_valid_aba_routing("121000358") is True
    assert is_valid_aba_routing("123456789") is False


def test_sanitize_text_masks_inline_us_pii_patterns() -> None:
    raw_log = (
        "Payment failed for Jane Marie Doe (SSN=412-88-9012, ITIN=912-70-1234, "
        "EIN=12-3456789, Passport=A12345678, DOB=04/23/1988, Phone=+1 (415) 555-0198, "
        "Email=jane.doe@enterprise.io, Address=742 Evergreen Terrace, Austin, TX 78701-1234, "
        "Card=4532-7788-9900-1234, ABA=021000021, Account=889900112233, "
        "IBAN=US64SVBKUS6S3300958879, IP=73.162.88.41, MAC=00:1B:44:11:3A:B7, "
        "Device=dev_ios_99887766-5544-3322-1100, "
        "DB=postgresql://billing_admin:ProdDbPass99!@db.internal:5432/prod, "
        "Auth=Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload1234.sig5678, "
        "password=SuperSecretPassword!2026#Prod)"
    )
    cleaned = sanitize_text(raw_log)
    for forbidden in FORBIDDEN_RAW_US_PII_VALUES:
        assert forbidden not in cleaned, f"Raw PII '{forbidden}' leaked in sanitize_text output"


def test_all_four_sentry_fixtures_have_zero_pii_after_sanitization() -> None:
    scenario_routes = [
        ("discount-bug", "sentry_discount_none_bug.json"),
        ("zero-division", "sentry_zero_division_installments.json"),
        ("type-mismatch", "sentry_type_mismatch_billing.json"),
        ("breadcrumb-flood", "sentry_breadcrumb_flood_settlement.json"),
    ]

    for route_slug, fixture_filename in scenario_routes:
        # Ensure latest fixture is generated
        client.post(
            f"/api/scenarios/{route_slug}?user_email=jane.doe@enterprise.io&session_token=tok_live_9988776655",
            headers={
                "Authorization": "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.testpayload123.signature456",
                "Cookie": "session_id=sess_live_998877665544332211",
                "X-Customer-SSN": "412-88-9012",
                "X-Api-Key": "api_key_mock_51NzPiiSecretKey987654321",
                "X-Device-Mac": "00:1B:44:11:3A:B7",
                "X-Forwarded-For": "73.162.88.41",
            },
        )

        fixture_path = settings.fixtures_dir / fixture_filename
        raw_event = json.loads(fixture_path.read_text(encoding="utf-8"))
        sanitized_event = sanitize_sentry_event(raw_event, max_breadcrumbs=10)
        serialized_sanitized = json.dumps(sanitized_event)

        # 1. Assert ZERO raw PII values survive anywhere in the sanitized JSON
        for forbidden in FORBIDDEN_RAW_US_PII_VALUES:
            assert forbidden not in serialized_sanitized, (
                f"PII leak detected in {fixture_filename}: '{forbidden}' survived sanitization"
            )

        # 2. Assert stacktrace technical metadata is 100% preserved for the LLM
        raw_frames = raw_event["exception"]["values"][0]["stacktrace"]["frames"]
        san_frames = sanitized_event["exception"]["values"][0]["stacktrace"]["frames"]
        assert len(san_frames) == len(raw_frames)
        for raw_f, san_f in zip(raw_frames, san_frames, strict=True):
            assert san_f["filename"] == raw_f["filename"]
            assert san_f["function"] == raw_f["function"]
            assert san_f["lineno"] == raw_f["lineno"]
            assert san_f["context_line"] == raw_f["context_line"]


def test_breadcrumb_flood_is_collapsed_and_truncated() -> None:
    fixture_path = settings.fixtures_dir / "sentry_breadcrumb_flood_settlement.json"
    raw_event = json.loads(fixture_path.read_text(encoding="utf-8"))
    raw_crumbs = raw_event["breadcrumbs"]["values"]
    assert len(raw_crumbs) >= 35

    sanitized_event = sanitize_sentry_event(raw_event, max_breadcrumbs=8)
    san_crumbs = sanitized_event["breadcrumbs"]["values"]
    assert len(san_crumbs) <= 8
    assert any("COLLAPSED 35 REDUNDANT POLLING BREADCRUMBS" in c.get("message", "") for c in san_crumbs)


def test_custom_sensitive_fields_config_add_and_override() -> None:
    assert DEFAULT_CONFIG_PATH.exists()
    custom_cfg = load_sanitizer_config(DEFAULT_CONFIG_PATH)

    # 1. Add a new exact field and override an existing field mask
    custom_cfg.add_sensitive_field("medicare_mbi", "[MASKED_HIPAA_MBI]")
    custom_cfg.add_sensitive_field("ssn", "[CUSTOM_REDACTED_SSN]")

    # 2. Add a new substring rule
    custom_cfg.add_substring_rule(["patient_mrn"], "[MASKED_MRN]")

    # 3. Add a custom regex rule
    custom_cfg.add_regex_rule(
        name="custom_mrn_pattern",
        pattern=r"\bMRN-\d{6}\b",
        replacement="[MASKED_MRN]",
    )

    sample_payload = {
        "medicare_mbi": "1EG4-TE5-MK72",
        "ssn": "412-88-9012",
        "primary_patient_mrn": "998877",
        "log_note": "Admitted patient with record MRN-654321",
    }
    cleaned = sanitize_payload(sample_payload, config=custom_cfg)
    assert cleaned["medicare_mbi"] == "[MASKED_HIPAA_MBI]"
    assert cleaned["ssn"] == "[CUSTOM_REDACTED_SSN]"
    assert cleaned["primary_patient_mrn"] == "[MASKED_MRN]"
    assert cleaned["log_note"] == "Admitted patient with record [MASKED_MRN]"

