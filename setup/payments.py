import hashlib
import hmac
import secrets
from decimal import Decimal

import requests
from django.conf import settings

from .models import RegistrationPayment


class PaymentGatewayError(Exception):
    pass


def _razorpay_request(method, path, data=None):
    key_id = settings.RAZORPAY_KEY_ID
    key_secret = settings.RAZORPAY_KEY_SECRET
    if not key_id or not key_secret:
        raise PaymentGatewayError(
            "Online payments are not configured. Please contact the tournament organizer."
        )

    try:
        response = requests.request(
            method,
            f"https://api.razorpay.com/v1/{path.lstrip('/')}",
            auth=(key_id, key_secret),
            json=data,
            timeout=15,
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise PaymentGatewayError("The payment provider returned an invalid response.")
        return data
    except requests.RequestException as error:
        raise PaymentGatewayError(
            "The payment provider could not complete the request. Please try again."
        ) from error


def create_registration_order(registration):
    amount = registration.tournament.registration_fee
    amount_paise = int((amount * Decimal("100")).quantize(Decimal("1")))
    order = _razorpay_request(
        "POST",
        "orders",
        {
            "amount": amount_paise,
            "currency": "INR",
            "receipt": f"team-{registration.id}-{secrets.token_hex(6)}",
            "notes": {
                "registration_id": str(registration.id),
                "tournament_id": str(registration.tournament_id),
            },
        },
    )
    if (
        not order.get("id")
        or order.get("amount") != amount_paise
        or order.get("currency") != "INR"
    ):
        raise PaymentGatewayError(
            "The payment provider returned an invalid order. Please try again."
        )
    return RegistrationPayment.objects.create(
        registration=registration,
        provider_order_id=order["id"],
        amount=amount,
        currency="INR",
    )


def create_demo_registration_order(registration):
    return RegistrationPayment.objects.create(
        registration=registration,
        provider_order_id=f"demo_order_{secrets.token_hex(12)}",
        amount=registration.tournament.registration_fee,
        currency="INR",
    )


def verify_and_capture_payment(payment, payment_id, signature):
    expected_signature = hmac.new(
        settings.RAZORPAY_KEY_SECRET.encode("utf-8"),
        f"{payment.provider_order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected_signature, signature):
        raise PaymentGatewayError("Payment verification failed. No registration was confirmed.")

    provider_payment = _razorpay_request("GET", f"payments/{payment_id}")
    expected_amount = int((payment.amount * Decimal("100")).quantize(Decimal("1")))
    if (
        provider_payment.get("order_id") != payment.provider_order_id
        or provider_payment.get("amount") != expected_amount
        or provider_payment.get("currency") != payment.currency
    ):
        raise PaymentGatewayError("The payment details do not match this registration.")

    if provider_payment.get("status") == "authorized":
        provider_payment = _razorpay_request(
            "POST",
            f"payments/{payment_id}/capture",
            {"amount": expected_amount, "currency": payment.currency},
        )
    if provider_payment.get("status") != "captured":
        raise PaymentGatewayError("Payment has not been captured. Please try checkout again.")

    return provider_payment


def refund_registration_payment(payment_id, amount, currency):
    if currency != "INR":
        raise PaymentGatewayError(
            "The payment currency cannot be refunded automatically. Please contact support."
        )
    amount_paise = int((amount * Decimal("100")).quantize(Decimal("1")))
    refund = _razorpay_request(
        "POST",
        f"payments/{payment_id}/refund",
        {"amount": amount_paise, "notes": {"reason": "registration_unavailable"}},
    )
    if not refund.get("id") or refund.get("amount") != amount_paise:
        raise PaymentGatewayError(
            "The payment was captured but could not be refunded automatically. Please contact support."
        )
