import pytest
from unittest.mock import patch
from dummy_app.services.auth_billing_service import reconcile_settlement_batch

def test_reconcile_settlement_batch_none_code():
    """Test that reconcile_settlement_batch handles None settlement_code gracefully."""
    batch_payload = {
        "batch_id": "BATCH-ACH-20261117",
        "customer_context": {
            "email": "user@example.com",
            "ssn": "000-00-0000"
        },
        "transactions": [
            {
                "tx_id": "TX-990011",
                "settlement_code": None,
                "amount": 5840.0
            }
        ]
    }
    
    with patch("dummy_app.services.auth_billing_service.sentry_sdk"):
        result = reconcile_settlement_batch(batch_payload)
    
    assert result["transaction_id"] == "TX-990011"
    assert result["settlement_code"] == ""
    assert result["amount"] == 5840.0

def test_reconcile_settlement_batch_happy_path():
    """Test that reconcile_settlement_batch works correctly with a valid settlement_code."""
    batch_payload = {
        "batch_id": "BATCH-ACH-20261117",
        "customer_context": {
            "email": "user@example.com"
        },
        "transactions": [
            {
                "tx_id": "TX-990011",
                "settlement_code": "  ach_ref_123  ",
                "amount": 5840.0
            }
        ]
    }
    
    with patch("dummy_app.services.auth_billing_service.sentry_sdk"):
        result = reconcile_settlement_batch(batch_payload)
    
    assert result["settlement_code"] == "ACH_REF_123"
    assert result["transaction_id"] == "TX-990011"
