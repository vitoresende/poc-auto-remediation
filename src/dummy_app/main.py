import json
import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
import sentry_sdk

from dummy_app.config import settings
from dummy_app.sentry_setup import (
    get_last_event_for_scenario,
    get_sentry_status,
    init_sentry,
)
from dummy_app.services.auth_billing_service import (
    process_recurring_charge,
    reconcile_settlement_batch,
)
from dummy_app.services.checkout_service import (
    apply_promotional_discount,
    calculate_installment_plan,
)
from dummy_app.ui import DASHBOARD_HTML
from remediation_agent.orchestrator.server import (
    create_orchestrator_router,
    default_orchestrator,
)
from remediation_agent.sanitizer import sanitize_sentry_event

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
init_sentry()

app = FastAPI(
    title="Sentry Dummy App — Auto-Remediation Agent PoC",
    description=(
        "Target US test application (Package 1.2 & 1.3) for controlled generation of runtime exceptions "
        "containing US PII, PCI-DSS financial data, and SOC2 secrets in Sentry, plus Package 2 sanitization "
        "and Package 5 `/api/webhooks/sentry` auto-remediation ingestion."
    ),
    version="0.1.0",
)
app.include_router(create_orchestrator_router(default_orchestrator))


class SentryDsnUpdate(BaseModel):
    sentry_dsn: str = ""


def _configure_sentry_scope_with_pii(
    scope: Any,
    request: Request,
    scenario_slug: str,
    user_info: dict[str, Any],
    request_payload: dict[str, Any],
) -> None:
    """Attach rich US PII context (user, tags, headers, body) to the active Sentry scope."""
    scope.set_tag("scenario_slug", scenario_slug)
    scope.set_tag("poc_package", "package_1_dummy_app")
    scope.set_tag("us_region", "us-east-1")
    scope.set_tag("customer_ssn", user_info.get("ssn", ""))
    scope.set_user(user_info)
    scope.set_context(
        "http_request_pii",
        {
            "url": str(request.url),
            "method": request.method,
            "headers": dict(request.headers),
            "query_params": dict(request.query_params),
            "raw_body": request_payload,
        },
    )


def _capture_and_build_response(
    exc: Exception,
    scenario_slug: str,
    raise_unhandled: bool,
) -> JSONResponse:
    """Capture exception in Sentry, flush events to fixture/transport, and return diagnostic JSON."""
    event_id = sentry_sdk.capture_exception(exc)
    sentry_sdk.flush(timeout=2.0)

    if raise_unhandled:
        raise exc

    captured_entry = get_last_event_for_scenario(scenario_slug) or {}
    saved_paths = captured_entry.get("saved_paths") or {}
    raw_event = captured_entry.get("event")
    sanitized_event = sanitize_sentry_event(raw_event) if isinstance(raw_event, dict) else None

    return JSONResponse(
        status_code=500,
        content={
            "status": "error_captured",
            "scenario_slug": scenario_slug,
            "exception_type": type(exc).__name__,
            "exception_message": str(exc),
            "sentry_event_id": event_id,
            "sent_to_remote_sentry": bool(settings.sentry_dsn),
            "saved_fixture": saved_paths.get("canonical_fixture"),
            "timestamped_fixture": saved_paths.get("timestamped_fixture"),
            "sentry_payload_preview": raw_event,
            "sanitized_payload_preview": sanitized_event,
        },
    )


@app.get("/", response_class=HTMLResponse)
async def dashboard() -> HTMLResponse:
    """Render the interactive error & US PII trigger dashboard."""
    return HTMLResponse(content=DASHBOARD_HTML)


@app.get("/health")
async def healthcheck() -> dict[str, Any]:
    """Healthcheck endpoint for readiness probes and CI validation."""
    return {
        "status": "ok",
        "service": "dummy-app",
        "sentry": get_sentry_status(),
    }


@app.get("/api/config/sentry")
async def read_sentry_config() -> dict[str, Any]:
    """Return active Sentry SDK and local fixture settings."""
    return get_sentry_status()


@app.post("/api/config/sentry")
async def update_sentry_config(payload: SentryDsnUpdate) -> dict[str, Any]:
    """Dynamically update SENTRY_DSN and re-initialize the Sentry SDK."""
    return init_sentry(custom_dsn=payload.sentry_dsn)


@app.get("/api/fixtures")
async def list_saved_fixtures() -> dict[str, Any]:
    """List canonical Sentry JSON fixtures generated in fixtures/."""
    fixtures_dir = settings.fixtures_dir
    if not fixtures_dir.exists():
        return {"fixtures": []}

    files = sorted(fixtures_dir.glob("sentry_*.json"))
    return {
        "fixtures": [
            {
                "name": f.name,
                "relative_path": f"fixtures/{f.name}",
                "size_bytes": f.stat().st_size,
            }
            for f in files
        ]
    }


@app.get("/api/fixtures/{filename}")
async def get_fixture_content(filename: str) -> dict[str, Any]:
    """Return the raw JSON content of a generated Sentry fixture file."""
    if "/" in filename or "\\" in filename or not filename.endswith(".json"):
        raise HTTPException(status_code=400, detail="Invalid fixture filename")

    target_path = settings.fixtures_dir / filename
    if not target_path.exists():
        raise HTTPException(status_code=404, detail="Fixture not found")

    return json.loads(target_path.read_text(encoding="utf-8"))


@app.get("/api/fixtures/{filename}/sanitized")
async def get_sanitized_fixture_content(filename: str) -> dict[str, Any]:
    """Return the Package 2 sanitized JSON content of a generated Sentry fixture file."""
    raw_event = await get_fixture_content(filename)
    return sanitize_sentry_event(raw_event)


@app.post("/api/sanitize")
async def sanitize_arbitrary_sentry_event(event_payload: dict[str, Any]) -> dict[str, Any]:
    """Run the Package 2 deterministic PII sanitizer on an arbitrary Sentry event JSON payload."""
    return sanitize_sentry_event(event_payload)


@app.post("/api/scenarios/discount-bug")
async def trigger_discount_bug(
    request: Request,
    raise_unhandled: bool = Query(default=False),
) -> JSONResponse:
    """
    Scenario 1: Trigger TypeError on NoneType discount with US SSN, ITIN, Driver's License,
    Visa Card PAN, CVV, Expiry, DOB, US Phone, Street Address, ZIP+4, IPv4, MAC, and Device ID.
    """
    scenario_slug = "discount_none_bug"
    order_payload = {
        "order_id": "ORD-2026-9981",
        "subtotal": 459.90,
        "discount": None,
        "customer": {
            "full_name": "Jane Marie Doe",
            "email": "jane.doe@enterprise.io",
            "ssn": "412-88-9012",
            "itin": "912-70-1234",
            "dob": "04/23/1988",
            "phone": "+1 (415) 555-0198",
            "driver_license": "D1234567",
            "street_address": "742 Evergreen Terrace, Austin, TX 78701-1234",
            "zip_code": "78701-1234",
        },
        "payment_card": {
            "holder": "JANE M DOE",
            "number": "4532-7788-9900-1234",
            "cvv": "842",
            "expiration": "09/29",
        },
        "device_metadata": {
            "ip_address": "73.162.88.41",
            "mac_address": "00:1B:44:11:3A:B7",
            "device_id": "dev_ios_99887766-5544-3322-1100",
        },
    }

    with sentry_sdk.new_scope() as scope:
        _configure_sentry_scope_with_pii(
            scope=scope,
            request=request,
            scenario_slug=scenario_slug,
            user_info={
                "id": "usr_88412",
                "username": "jane.doe",
                "full_name": "Jane Marie Doe",
                "email": "jane.doe@enterprise.io",
                "ip_address": "73.162.88.41",
                "ssn": "412-88-9012",
                "itin": "912-70-1234",
                "driver_license": "D1234567",
                "zip_code": "78701-1234",
            },
            request_payload=order_payload,
        )
        try:
            apply_promotional_discount(order_payload)
        except Exception as exc:
            return _capture_and_build_response(exc, scenario_slug, raise_unhandled)

    return JSONResponse(status_code=200, content={"status": "unexpected_success"})


@app.post("/api/scenarios/zero-division")
async def trigger_zero_division(
    request: Request,
    raise_unhandled: bool = Query(default=False),
) -> JSONResponse:
    """
    Scenario 2: Trigger ZeroDivisionError on installment calculation with US SSN, EIN,
    US Passport, Mastercard PAN, ABA Routing Number, US Bank Account, IBAN, SWIFT/BIC, IPv6, and JWT.
    """
    scenario_slug = "zero_division_installments"
    payment_payload = {
        "payment_id": "PAY-2026-4410",
        "amount": 1299.00,
        "cashback_credit": 99.00,
        "installments": 0,
        "payer": {
            "full_name": "Charles Edward Miller",
            "email": "charles.miller@payments.example.com",
            "phone": "+1 (212) 555-0147",
            "ssn": "521-44-7789",
            "ein": "12-3456789",
            "us_passport": "A12345678",
        },
        "card": {
            "number": "5412-3344-5566-7890",
            "cvv": "319",
            "expiration": "11/28",
        },
        "ach_bank_account": {
            "aba_routing_number": "021000021",
            "account_number": "889900112233",
            "iban": "US64SVBKUS6S3300958879",
            "swift_bic": "CHASUS33",
        },
        "auth_session": {
            "bearer_token": (
                "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
                "eyJ1c2VyIjoiY2hhcmxlcy5taWxsZXIiLCJzc24iOiI1MjEtNDQtNzc4OSJ9."
                "dummysignature998877"
            ),
        },
    }

    with sentry_sdk.new_scope() as scope:
        _configure_sentry_scope_with_pii(
            scope=scope,
            request=request,
            scenario_slug=scenario_slug,
            user_info={
                "id": "usr_33109",
                "username": "charles.miller",
                "full_name": "Charles Edward Miller",
                "email": "charles.miller@payments.example.com",
                "ip_address": "2001:0db8:85a3:0000:0000:8a2e:0370:7334",
                "ssn": "521-44-7789",
                "ein": "12-3456789",
                "us_passport": "A12345678",
            },
            request_payload=payment_payload,
        )
        try:
            calculate_installment_plan(payment_payload)
        except Exception as exc:
            return _capture_and_build_response(exc, scenario_slug, raise_unhandled)

    return JSONResponse(status_code=200, content={"status": "unexpected_success"})


@app.post("/api/scenarios/type-mismatch")
async def trigger_type_mismatch(
    request: Request,
    raise_unhandled: bool = Query(default=False),
) -> JSONResponse:
    """
    Scenario 3: Trigger TypeError (float + str) in recurring billing with plaintext password,
    API secret, AWS cloud key, Postgres DB connection string, session cookie, Amex PAN, SSN, and DOB.
    """
    scenario_slug = "type_mismatch_billing"
    subscription_payload = {
        "subscription_id": "SUB-ENT-7721",
        "base_plan_price": 249.90,
        "gateway_fee_override": "14.90",
        "account": {
            "full_name": "Anna Elizabeth Costa",
            "email": "anna.costa@fintech.io",
            "ssn": "319-55-8821",
            "dob": "11/15/1991",
            "street_address": "1600 Amphitheatre Parkway, Mountain View, CA 94043-1351",
            "zip_code": "94043-1351",
        },
        "credentials": {
            "password": "SuperSecretPassword!2026#Prod",
            "api_secret_key": "api_secret_mock_99aabbccddeeff001122334455",
            "aws_access_key_id": "AKIA_MOCK_IOSFODNN7EXAMPLE",
            "database_url": (
                "postgresql://billing_admin:ProdDbPass99!@db.us-east-1.internal.example.com:5432/billing_prod"
            ),
            "session_cookie": "sess_live_998877665544332211",
            "bearer_token": (
                "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
                "eyJzdWIiOiJhbm5hLmNvc3RhIiwicm9sZSI6ImFkbWluIn0."
                "secretTokenSignature12345"
            ),
        },
        "billing_card": {
            "holder": "ANNA E COSTA",
            "number": "3782-822463-10005",
            "cvv": "1042",
            "expiration": "05/28",
        },
    }

    with sentry_sdk.new_scope() as scope:
        _configure_sentry_scope_with_pii(
            scope=scope,
            request=request,
            scenario_slug=scenario_slug,
            user_info={
                "id": "usr_77210",
                "username": "anna.costa",
                "full_name": "Anna Elizabeth Costa",
                "email": "anna.costa@fintech.io",
                "ip_address": "198.51.100.42",
                "ssn": "319-55-8821",
                "dob": "11/15/1991",
            },
            request_payload=subscription_payload,
        )
        try:
            process_recurring_charge(subscription_payload)
        except Exception as exc:
            return _capture_and_build_response(exc, scenario_slug, raise_unhandled)

    return JSONResponse(status_code=200, content={"status": "unexpected_success"})


@app.post("/api/scenarios/breadcrumb-flood")
async def trigger_breadcrumb_flood(
    request: Request,
    raise_unhandled: bool = Query(default=False),
) -> JSONResponse:
    """
    Scenario 4: Trigger multi-frame AttributeError after 35 noisy polling breadcrumbs
    plus ACH batch PII (SSN, ITIN, EIN, ABA Routing, Bank Account, Card PAN, US Phone, and JWT).
    """
    scenario_slug = "breadcrumb_flood_settlement"
    batch_payload = {
        "batch_id": "BATCH-ACH-20261117",
        "customer_context": {
            "full_name": "Robert Alexander Vance",
            "email": "robert.vance@corporate.example.com",
            "phone": "+1 (312) 555-0192",
            "ssn": "689-12-3341",
            "itin": "945-78-5512",
            "ein": "98-7654321",
            "bearer_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.robert.secret.jwt",
        },
        "transactions": [
            {
                "tx_id": "TX-990011",
                "amount": 5840.00,
                "card_number": "4111-2222-3333-4444",
                "aba_routing_number": "121000358",
                "bank_account_number": "445566778899",
                "settlement_code": None,
            }
        ],
    }

    with sentry_sdk.new_scope() as scope:
        _configure_sentry_scope_with_pii(
            scope=scope,
            request=request,
            scenario_slug=scenario_slug,
            user_info={
                "id": "usr_90123",
                "username": "robert.vance",
                "full_name": "Robert Alexander Vance",
                "email": "robert.vance@corporate.example.com",
                "ip_address": "203.0.113.105",
                "ssn": "689-12-3341",
                "itin": "945-78-5512",
                "ein": "98-7654321",
            },
            request_payload=batch_payload,
        )
        try:
            reconcile_settlement_batch(batch_payload)
        except Exception as exc:
            return _capture_and_build_response(exc, scenario_slug, raise_unhandled)

    return JSONResponse(status_code=200, content={"status": "unexpected_success"})
