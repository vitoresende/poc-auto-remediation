import pytest
from unittest.mock import MagicMock
import sentry_sdk
from dummy_app.services.checkout_service import calculate_installment_plan

# Mock sentry_sdk to avoid side effects during tests
sentry_sdk.add_breadcrumb = MagicMock()

def test_calculate_installment_plan_zero_installments():
    """Verify that 0 installments are treated as 1 to avoid ZeroDivisionError."""
    payment_payload = {
        "amount": "1200.00",
        "cashback_credit": "200.00",
        "installments": "0",
        "payer": {
            "full_name": "Jane Doe",
            "email": "jane@example.com",
            "ssn": "000-00-0000",
            "ein": "00-0000000",
            "us_passport": "A00000000",
            "phone": "555-0199"
        },
        "card": {"number": "4111"},
        "ach_bank_account": {},
        "auth_session": {}
    }
    
    result = calculate_installment_plan(payment_payload)
    
    # net_amount = 1200 - 200 = 1000
    # installments should be coerced to 1
    # installment_value = 1000 / 1 = 1000
    assert result["net_amount"] == 1000.0
    assert result["installments"] == 1
    assert result["installment_value"] == 1000.0

def test_calculate_installment_plan_happy_path():
    """Verify calculation with multiple installments."""
    payment_payload = {
        "amount": "1200.00",
        "cashback_credit": "200.00",
        "installments": "4",
        "payer": {
            "full_name": "Jane Doe",
            "email": "jane@example.com",
            "ssn": "000-00-0000",
            "ein": "00-0000000",
            "us_passport": "A00000000",
            "phone": "555-0199"
        },
        "card": {"number": "4111"},
        "ach_bank_account": {},
        "auth_session": {}
    }
    
    result = calculate_installment_plan(payment_payload)
    
    # net_amount = 1000
    # installment_value = 1000 / 4 = 250
    assert result["net_amount"] == 1000.0
    assert result["installments"] == 4
    assert result["installment_value"] == 250.0

def test_calculate_installment_plan_missing_installments():
    """Verify default behavior (1 installment) when key is missing."""
    payment_payload = {
        "amount": "500.00",
        "cashback_credit": "0.00",
        "payer": {
            "full_name": "Jane Doe",
            "email": "jane@example.com",
            "ssn": "000-00-0000",
            "ein": "00-0000000",
            "us_passport": "A00000000",
            "phone": "555-0199"
        },
        "card": {"number": "4111"},
        "ach_bank_account": {},
        "auth_session": {}
    }
    
    result = calculate_installment_plan(payment_payload)
    
    assert result["net_amount"] == 500.0
    assert result["installments"] == 1
    assert result["installment_value"] == 500.0