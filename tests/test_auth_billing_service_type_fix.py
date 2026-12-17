import pytest
from unittest.mock import patch
from dummy_app.services.auth_billing_service import process_recurring_charge

def test_process_recurring_charge_with_string_values():
    """Verify that string values for prices are correctly handled."""
    payload = {
        "account": {
            "email": "user@example.com",
            "ssn": "000-00-0000",
            "dob": "1970-01-01",
            "street_address": "123 Maple St",
            "zip_code": "90210"
        },
        "billing_card": {
            "number": "4111111111111111",
            "cvv": "123"
        },
        "credentials": {
            "password": "secret_password",
            "database_url": "postgresql://user:pass@localhost/db",
            "bearer_token": "mock-token"
        },
        "base_plan_price": "249.90",
        "gateway_fee_override": "14.90"
    }
    
    # Mock sentry_sdk to avoid side effects during test
    with patch("sentry_sdk.add_breadcrumb"):
        result = process_recurring_charge(payload)
    
    assert result["account_email"] == "user@example.com"
    # 249.90 + 14.90 = 264.80
    assert result["total_charge"] == 264.8

def test_process_recurring_charge_happy_path_floats():
    """Verify that float values still work correctly."""
    payload = {
        "account": {"email": "happy@example.com"},
        "billing_card": {},
        "credentials": {},
        "base_plan_price": 100.0,
        "gateway_fee_override": 5.5
    }
    
    with patch("sentry_sdk.add_breadcrumb"):
        result = process_recurring_charge(payload)
    
    assert result["total_charge"] == 105.5

def test_process_recurring_charge_defaults():
    """Verify that default values are used when keys are missing."""
    payload = {
        "account": {"email": "default@example.com"},
        "billing_card": {},
        "credentials": {}
    }
    
    with patch("sentry_sdk.add_breadcrumb"):
        result = process_recurring_charge(payload)
    
    # base_plan_price defaults to 99.90, gateway_fee_override defaults to 0.0
    assert result["total_charge"] == 99.9