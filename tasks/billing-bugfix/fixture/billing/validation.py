"""Input validation helpers shared by the API layer and importers."""

from __future__ import annotations

import re
from datetime import date

from .money import is_supported_currency, to_decimal

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")
_CUSTOMER_ID_RE = re.compile(r"^cus_[A-Za-z0-9]{6,}$")
_SUBSCRIPTION_ID_RE = re.compile(r"^sub_[A-Za-z0-9]{6,}$")
_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{7,127}$")
_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")

POSTAL_PATTERNS = {
    "JP": re.compile(r"^\d{3}-\d{4}$"),
    "US": re.compile(r"^\d{5}(-\d{4})?$"),
    "CA": re.compile(r"^[A-Z]\d[A-Z] ?\d[A-Z]\d$"),
    "GB": re.compile(r"^[A-Z]{1,2}\d[A-Z\d]? ?\d[A-Z]{2}$"),
    "DE": re.compile(r"^\d{5}$"),
    "FR": re.compile(r"^\d{5}$"),
    "AU": re.compile(r"^\d{4}$"),
    "KR": re.compile(r"^\d{5}$"),
}


def validate_email(email):
    if not isinstance(email, str) or not _EMAIL_RE.match(email.strip()):
        raise ValueError(f"invalid email address: {email!r}")
    return email.strip().lower()


def normalize_email(email):
    return validate_email(email)


def is_valid_email(email):
    try:
        validate_email(email)
        return True
    except ValueError:
        return False


def validate_customer_id(customer_id):
    if not isinstance(customer_id, str) or not _CUSTOMER_ID_RE.match(
        customer_id
    ):
        raise ValueError(f"invalid customer id: {customer_id!r}")
    return customer_id


def validate_subscription_id(subscription_id):
    if not isinstance(subscription_id, str) or not _SUBSCRIPTION_ID_RE.match(
        subscription_id
    ):
        raise ValueError(f"invalid subscription id: {subscription_id!r}")
    return subscription_id


def validate_idempotency_key(key):
    """Keys are 8-128 chars of letters, digits, '-' and '_'."""
    if not isinstance(key, str) or not _IDEMPOTENCY_KEY_RE.match(key):
        raise ValueError(f"invalid idempotency key: {key!r}")
    return key


def validate_country_code(country):
    if not isinstance(country, str):
        raise ValueError(f"invalid country code: {country!r}")
    code = country.strip().upper()
    if not _COUNTRY_RE.match(code):
        raise ValueError(f"invalid country code: {country!r}")
    return code


def validate_currency_code(currency):
    if not is_supported_currency(currency):
        raise ValueError(f"unsupported currency: {currency!r}")
    return currency.strip().upper()


def validate_positive_amount(amount, field="amount"):
    value = to_decimal(amount)
    if value <= 0:
        raise ValueError(f"{field} must be positive")
    return value


def validate_non_negative_amount(amount, field="amount"):
    value = to_decimal(amount)
    if value < 0:
        raise ValueError(f"{field} must not be negative")
    return value


def validate_date_range(start, end, field="date range"):
    if not isinstance(start, date) or not isinstance(end, date):
        raise ValueError(f"{field} bounds must be dates")
    if end < start:
        raise ValueError(f"{field} ends before it starts")
    return start, end


def validate_postal_code(country, postal_code):
    code = validate_country_code(country)
    if not isinstance(postal_code, str) or not postal_code.strip():
        raise ValueError("postal code must be a non-empty string")
    cleaned = postal_code.strip().upper()
    pattern = POSTAL_PATTERNS.get(code)
    if pattern is not None and not pattern.match(cleaned):
        raise ValueError(f"invalid {code} postal code: {postal_code!r}")
    return cleaned


def luhn_check(card_number):
    """Standard Luhn checksum for payment card numbers."""
    digits = [int(ch) for ch in str(card_number) if ch.isdigit()]
    if len(digits) < 12 or len(digits) > 19:
        return False
    total = 0
    for index, digit in enumerate(reversed(digits)):
        if index % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def card_brand(card_number):
    digits = "".join(ch for ch in str(card_number) if ch.isdigit())
    if digits.startswith("4"):
        return "visa"
    if digits[:2] in {"51", "52", "53", "54", "55"} or (
        digits[:4].isdigit() and 2221 <= int(digits[:4]) <= 2720
    ):
        return "mastercard"
    if digits[:2] in {"34", "37"}:
        return "amex"
    if digits.startswith("6"):
        return "discover"
    if digits[:2] in {"35"}:
        return "jcb"
    return "unknown"


def mask_card(card_number):
    digits = "".join(ch for ch in str(card_number) if ch.isdigit())
    if len(digits) < 4:
        raise ValueError("card number too short to mask")
    return "*" * (len(digits) - 4) + digits[-4:]


def validate_card(card_number, exp_month, exp_year, today):
    digits = "".join(ch for ch in str(card_number) if ch.isdigit())
    if not luhn_check(digits):
        raise ValueError("card number failed checksum")
    if not 1 <= exp_month <= 12:
        raise ValueError("expiry month out of range")
    if (exp_year, exp_month) < (today.year, today.month):
        raise ValueError("card is expired")
    return {"brand": card_brand(digits), "last4": digits[-4:]}


def sanitize_name(name, max_length=100):
    if not isinstance(name, str):
        raise ValueError("name must be a string")
    cleaned = " ".join(name.split())
    if not cleaned:
        raise ValueError("name must not be empty")
    if len(cleaned) > max_length:
        raise ValueError(f"name exceeds {max_length} characters")
    return cleaned


def parse_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "yes", "1", "on"}:
            return True
        if lowered in {"false", "no", "0", "off"}:
            return False
    raise ValueError(f"not a boolean value: {value!r}")


def validate_seat_count_value(seats):
    if isinstance(seats, bool) or not isinstance(seats, int):
        raise ValueError("seats must be an integer")
    if seats < 1 or seats > 100000:
        raise ValueError("seats out of range")
    return seats


def validate_percent(percent, field="percent"):
    value = to_decimal(percent)
    if value < 0 or value > 100:
        raise ValueError(f"{field} must be between 0 and 100")
    return value
