from typing import Any

import sentry_sdk


def apply_promotional_discount(order_payload: dict[str, Any]) -> dict[str, Any]:
    """
    Calculate the final checkout total after applying a promotional coupon.

    Intentional defect for Auto-Remediation PoC (Scenario 1 - KeyError / NoneType):
    Assumes `order_payload["discount"]` is always a populated dictionary with a
    `"percentage"` key. When a US customer checks out without a coupon (`"discount": None`),
    this raises `TypeError: 'NoneType' object is not subscriptable` while holding
    comprehensive US PII in local variables and breadcrumbs.
    """
    customer = order_payload.get("customer", {})
    payment_card = order_payload.get("payment_card", {})
    device_meta = order_payload.get("device_metadata", {})

    # Ensure discount is a dictionary to avoid TypeError when accessing keys
    if order_payload.get("discount") is None:
        order_payload["discount"] = {"percentage": 0}

    customer_name = customer.get("full_name", "Unknown Customer")
    customer_email = customer.get("email", "unknown@example.com")
    customer_ssn = customer.get("ssn", "000-00-0000")
    customer_itin = customer.get("itin", "900-70-0000")
    customer_dob = customer.get("dob", "01/01/1970")
    customer_phone = customer.get("phone", "+1 (000) 000-0000")
    driver_license = customer.get("driver_license", "D0000000")
    shipping_address = customer.get("street_address", "")
    zip_code = customer.get("zip_code", "00000-0000")

    card_number = payment_card.get("number", "0000-0000-0000-0000")
    card_cvv = payment_card.get("cvv", "000")
    card_expiry = payment_card.get("expiration", "00/00")
    client_ip = device_meta.get("ip_address", "0.0.0.0")
    mac_address = device_meta.get("mac_address", "00:00:00:00:00:00")

    sentry_sdk.add_breadcrumb(
        category="checkout.validation",
        message=(
            f"Validating checkout cart for {customer_name} "
            f"(SSN={customer_ssn}, ITIN={customer_itin}, DOB={customer_dob}, "
            f"Phone={customer_phone}, Email={customer_email}, "
            f"Address={shipping_address}, ZIP={zip_code})"
        ),
        level="info",
        data={
            "customer_name": customer_name,
            "customer_email": customer_email,
            "customer_ssn": customer_ssn,
            "customer_itin": customer_itin,
            "driver_license": driver_license,
            "shipping_address": shipping_address,
            "zip_code": zip_code,
            "card_pan": card_number,
            "card_cvv": card_cvv,
            "card_expiry": card_expiry,
            "client_ip": client_ip,
            "mac_address": mac_address,
        },
    )

    subtotal = float(order_payload.get("subtotal", 0.0))
    discount_block = order_payload["discount"]

    # BUG: discount_block can be None when no coupon is applied by the user
    discount_percentage = float(discount_block["percentage"])
    discount_amount = round(subtotal * (discount_percentage / 100.0), 2)
    final_total = round(subtotal - discount_amount, 2)

    return {
        "customer_email": customer_email,
        "subtotal": subtotal,
        "discount_amount": discount_amount,
        "final_total": final_total,
    }


def calculate_installment_plan(payment_payload: dict[str, Any]) -> dict[str, Any]:
    """
    Compute per-installment charges and ACH/card details for US checkout.

    Intentional defect for Auto-Remediation PoC (Scenario 2 - ZeroDivisionError):
    Does not validate `installments <= 0` before dividing `net_amount / installments`.
    When a one-click payment payload sends `installments = 0`, it raises
    `ZeroDivisionError` with US SSN, EIN, Passport, ABA Routing Number, Bank Account,
    Credit Card, and Bearer Token in local scope.
    """
    payer = payment_payload.get("payer", {})
    card_data = payment_payload.get("card", {})
    ach_bank = payment_payload.get("ach_bank_account", {})
    auth_session = payment_payload.get("auth_session", {})

    payer_name = payer.get("full_name", "Anonymous Buyer")
    payer_ssn = payer.get("ssn", "000-00-0000")
    payer_ein = payer.get("ein", "00-0000000")
    payer_passport = payer.get("us_passport", "A00000000")
    payer_email = payer.get("email", "buyer@example.com")
    payer_phone = payer.get("phone", "")

    raw_credit_card = card_data.get("number", "0000-0000-0000-0000")
    aba_routing_number = ach_bank.get("aba_routing_number", "000000000")
    bank_account_number = ach_bank.get("account_number", "000000000000")
    iban_code = ach_bank.get("iban", "")
    swift_bic = ach_bank.get("swift_bic", "")
    bearer_token = auth_session.get("bearer_token", "")

    sentry_sdk.add_breadcrumb(
        category="payment.gateway",
        message=(
            f"Preparing installment schedule for {payer_name} "
            f"(SSN={payer_ssn}, EIN={payer_ein}, Passport={payer_passport}, "
            f"Card={raw_credit_card}, ABA={aba_routing_number}, Account={bank_account_number})"
        ),
        level="info",
        data={
            "authorization": f"Bearer {bearer_token}",
            "payer_email": payer_email,
            "payer_phone": payer_phone,
            "payer_ssn": payer_ssn,
            "payer_ein": payer_ein,
            "aba_routing_number": aba_routing_number,
            "bank_account_number": bank_account_number,
            "iban": iban_code,
            "swift_bic": swift_bic,
        },
    )

    gross_amount = float(payment_payload.get("amount", 0.0))
    cashback_credit = float(payment_payload.get("cashback_credit", 0.0))
    installments_count = int(payment_payload.get("installments", 1))

    net_amount = gross_amount - cashback_credit

    # BUG: installments_count is 0 when client sends a single-payment order as 0 installments
    installment_value = round(net_amount / installments_count, 2)

    return {
        "payer_email": payer_email,
        "net_amount": net_amount,
        "installments": installments_count,
        "installment_value": installment_value,
    }
