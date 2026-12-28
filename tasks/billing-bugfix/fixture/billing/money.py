"""Money handling for the subscription billing service.

All monetary amounts are ``decimal.Decimal`` values.  Floats are rejected
at the boundary so binary floating point error can never leak into an
invoice.  Amounts are rounded to the minor unit of their currency (cents
for USD, whole yen for JPY, fils for KWD, and so on) whenever they are
stored or presented.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from functools import total_ordering


@dataclass(frozen=True)
class Currency:
    code: str
    name: str
    minor_units: int  # digits after the decimal point
    symbol: str


# ISO 4217 subset covering every market the service currently sells in.
_CURRENCY_ROWS = [
    ("USD", "US Dollar", 2, "$"),
    ("EUR", "Euro", 2, "€"),
    ("GBP", "Pound Sterling", 2, "£"),
    ("JPY", "Japanese Yen", 0, "¥"),
    ("CHF", "Swiss Franc", 2, "CHF "),
    ("CAD", "Canadian Dollar", 2, "$"),
    ("AUD", "Australian Dollar", 2, "$"),
    ("NZD", "New Zealand Dollar", 2, "$"),
    ("SGD", "Singapore Dollar", 2, "$"),
    ("HKD", "Hong Kong Dollar", 2, "$"),
    ("CNY", "Chinese Yuan", 2, "¥"),
    ("KRW", "South Korean Won", 0, "₩"),
    ("TWD", "Taiwan Dollar", 2, "$"),
    ("INR", "Indian Rupee", 2, "₹"),
    ("IDR", "Indonesian Rupiah", 2, "Rp"),
    ("THB", "Thai Baht", 2, "฿"),
    ("VND", "Vietnamese Dong", 0, "₫"),
    ("PHP", "Philippine Peso", 2, "₱"),
    ("MYR", "Malaysian Ringgit", 2, "RM"),
    ("SEK", "Swedish Krona", 2, "kr"),
    ("NOK", "Norwegian Krone", 2, "kr"),
    ("DKK", "Danish Krone", 2, "kr"),
    ("PLN", "Polish Zloty", 2, "zł"),
    ("CZK", "Czech Koruna", 2, "Kč"),
    ("HUF", "Hungarian Forint", 2, "Ft"),
    ("RON", "Romanian Leu", 2, "lei"),
    ("BGN", "Bulgarian Lev", 2, "лв"),
    ("HRK", "Croatian Kuna", 2, "kn"),
    ("TRY", "Turkish Lira", 2, "₺"),
    ("ZAR", "South African Rand", 2, "R"),
    ("BRL", "Brazilian Real", 2, "R$"),
    ("MXN", "Mexican Peso", 2, "$"),
    ("ARS", "Argentine Peso", 2, "$"),
    ("CLP", "Chilean Peso", 0, "$"),
    ("COP", "Colombian Peso", 2, "$"),
    ("PEN", "Peruvian Sol", 2, "S/"),
    ("AED", "UAE Dirham", 2, "د.إ"),
    ("SAR", "Saudi Riyal", 2, "ر.س"),
    ("ILS", "Israeli Shekel", 2, "₪"),
    ("KWD", "Kuwaiti Dinar", 3, "د.ك"),
    ("BHD", "Bahraini Dinar", 3, "د.ب"),
    ("OMR", "Omani Rial", 3, "ر.ع."),
    ("ISK", "Icelandic Krona", 0, "kr"),
]

CURRENCIES = {row[0]: Currency(*row) for row in _CURRENCY_ROWS}

ZERO = Decimal("0")


class CurrencyMismatchError(ValueError):
    """Raised when arithmetic mixes two different currencies."""


def get_currency(code):
    """Return the :class:`Currency` for an ISO code (case-insensitive)."""
    if not isinstance(code, str):
        raise ValueError(f"currency code must be a string: {code!r}")
    try:
        return CURRENCIES[code.strip().upper()]
    except KeyError:
        raise ValueError(f"unknown currency code: {code!r}") from None


def is_supported_currency(code):
    return isinstance(code, str) and code.strip().upper() in CURRENCIES


def supported_currencies():
    return sorted(CURRENCIES)


def to_decimal(value):
    """Coerce ``value`` to Decimal, rejecting floats and booleans."""
    if isinstance(value, bool):
        raise ValueError("boolean is not a monetary amount")
    if isinstance(value, float):
        raise ValueError("float amounts are not accepted; use str or Decimal")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        try:
            return Decimal(value.strip().replace(",", ""))
        except InvalidOperation:
            raise ValueError(f"not a valid amount: {value!r}") from None
    raise ValueError(f"unsupported amount type: {type(value).__name__}")


def minor_unit(currency_code):
    """Smallest representable amount, e.g. Decimal('0.01') for USD."""
    places = get_currency(currency_code).minor_units
    return Decimal(1).scaleb(-places)


def quantize_money(amount, currency_code):
    """Round ``amount`` to the currency's minor unit.

    Banker's rounding keeps long runs of half-cent line items from
    drifting systematically upward, which matches how the payment
    processor settles batches.
    """
    quantum = minor_unit(currency_code)
    return to_decimal(amount).quantize(quantum, rounding=ROUND_HALF_EVEN)


def to_minor_units(amount, currency_code):
    """Integer minor units, e.g. USD 12.34 -> 1234, JPY 500 -> 500."""
    places = get_currency(currency_code).minor_units
    scaled = quantize_money(amount, currency_code).scaleb(places)
    return int(scaled)


def from_minor_units(units, currency_code):
    if isinstance(units, bool) or not isinstance(units, int):
        raise ValueError("minor units must be an integer")
    places = get_currency(currency_code).minor_units
    return Decimal(units).scaleb(-places).quantize(minor_unit(currency_code))


@total_ordering
@dataclass(frozen=True)
class Money:
    amount: Decimal
    currency: str

    def __post_init__(self):
        currency = get_currency(self.currency)
        object.__setattr__(self, "currency", currency.code)
        object.__setattr__(
            self, "amount", quantize_money(self.amount, currency.code)
        )

    @classmethod
    def zero(cls, currency):
        return cls(ZERO, currency)

    def _check(self, other):
        if not isinstance(other, Money):
            raise TypeError(f"expected Money, got {type(other).__name__}")
        if other.currency != self.currency:
            raise CurrencyMismatchError(
                f"cannot combine {self.currency} with {other.currency}"
            )
        return other

    def __add__(self, other):
        self._check(other)
        return Money(self.amount + other.amount, self.currency)

    def __sub__(self, other):
        self._check(other)
        return Money(self.amount - other.amount, self.currency)

    def __neg__(self):
        return Money(-self.amount, self.currency)

    def __abs__(self):
        return Money(abs(self.amount), self.currency)

    def __mul__(self, factor):
        if isinstance(factor, Money):
            raise TypeError("cannot multiply Money by Money")
        return Money(self.amount * to_decimal(factor), self.currency)

    __rmul__ = __mul__

    def __truediv__(self, divisor):
        divisor = to_decimal(divisor)
        if divisor == 0:
            raise ValueError("division by zero")
        return Money(self.amount / divisor, self.currency)

    def __eq__(self, other):
        if not isinstance(other, Money):
            return NotImplemented
        return self.currency == other.currency and self.amount == other.amount

    def __lt__(self, other):
        self._check(other)
        return self.amount < other.amount

    def __hash__(self):
        return hash((self.amount, self.currency))

    @property
    def is_zero(self):
        return self.amount == 0

    @property
    def is_negative(self):
        return self.amount < 0

    @property
    def is_positive(self):
        return self.amount > 0

    def format(self):
        return format_money(self)

    def __str__(self):
        return format_money(self)

    def __repr__(self):
        return f"Money({str(self.amount)!r}, {self.currency!r})"


def format_money(money):
    """Human readable form, e.g. ``$1,234.56``, ``¥1,235``, ``-$1.00``."""
    currency = get_currency(money.currency)
    places = currency.minor_units
    value = abs(money.amount)
    text = f"{value:,.{places}f}"
    sign = "-" if money.amount < 0 else ""
    return f"{sign}{currency.symbol}{text}"


_AMOUNT_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def parse_money(text, currency_code):
    """Parse a plain decimal string into Money, rejecting junk input."""
    if not isinstance(text, str):
        raise ValueError("amount text must be a string")
    cleaned = text.strip().replace(",", "")
    if not _AMOUNT_RE.match(cleaned):
        raise ValueError(f"not a valid amount: {text!r}")
    return Money(Decimal(cleaned), currency_code)


def sum_money(items, currency_code):
    total = Money.zero(currency_code)
    for item in items:
        total = total + item
    return total


def allocate(amount, ratios, currency_code):
    """Split ``amount`` by ``ratios`` so the parts sum exactly to it.

    Uses the largest-remainder method: every part is floored to the
    minor unit, then leftover minor units go to the largest fractional
    remainders (ties broken by position).
    """
    amount = quantize_money(amount, currency_code)
    if amount < 0:
        raise ValueError("cannot allocate a negative amount")
    ratios = [to_decimal(r) for r in ratios]
    if not ratios:
        raise ValueError("ratios must not be empty")
    if any(r < 0 for r in ratios):
        raise ValueError("ratios must not be negative")
    total_ratio = sum(ratios)
    if total_ratio == 0:
        raise ValueError("at least one ratio must be positive")

    unit = minor_unit(currency_code)
    raw_parts = [amount * r / total_ratio for r in ratios]
    floored = [(part // unit) * unit for part in raw_parts]
    leftover_units = int((amount - sum(floored)) / unit)
    remainders = sorted(
        range(len(ratios)),
        key=lambda i: (raw_parts[i] - floored[i], -i),
        reverse=True,
    )
    parts = list(floored)
    for index in remainders[:leftover_units]:
        parts[index] += unit
    return parts


def convert(amount, rate, target_currency):
    """Convert an amount at ``rate`` into the target currency."""
    rate = to_decimal(rate)
    if rate <= 0:
        raise ValueError("exchange rate must be positive")
    return quantize_money(to_decimal(amount) * rate, target_currency)


def percentage_of(amount, percent, currency_code):
    """``percent`` percent of ``amount`` (percent=10 means 10%)."""
    percent = to_decimal(percent)
    return quantize_money(to_decimal(amount) * percent / Decimal(100), currency_code)


def clamp_money(amount, minimum, maximum, currency_code):
    amount = quantize_money(amount, currency_code)
    minimum = quantize_money(minimum, currency_code)
    maximum = quantize_money(maximum, currency_code)
    if minimum > maximum:
        raise ValueError("minimum exceeds maximum")
    return max(minimum, min(maximum, amount))
