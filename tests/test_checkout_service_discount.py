import pytest
from unittest.mock import patch
from dummy_app.services.checkout_service import apply_promotional_discount

@pytest.mark.parametrize("discount_value, expected_percentage", [
    (None, 0),
    ({"percentage": 15}, 15),
])
def test_apply_promotional_discount_logic(discount_value, expected_percentage):
    """Verify that None discounts are handled and valid discounts are preserved."""
    order_payload = {
        "subtotal": "100.0",
        "discount": discount_value,
        "customer": {"full_name": "Test User"}
    }
    with patch("sentry_sdk.add_breadcrumb"):
        result = apply_promotional_discount(order_payload)
        assert result["discount"]["percentage"] == expected_percentage

def test_apply_promotional_discount_missing_key():
    """Verify that missing discount key is handled gracefully."""
    order_payload = {
        "subtotal": "100.0",
        "customer": {"full_name": "Test User"}
    }
    with patch("sentry_sdk.add_breadcrumb"):
        result = apply_promotional_discount(order_payload)
        assert result["discount"]["percentage"] == 0