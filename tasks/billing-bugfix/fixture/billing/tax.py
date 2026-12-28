"""Consumption tax / VAT rates and calculations.

Rates are stored as fractions (``Decimal('0.10')`` means 10%).  A small
set of product categories is taxed at a reduced rate in some countries,
and a few categories are exempt everywhere we sell.  US sales tax is
handled at state level because there is no federal rate.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from .money import quantize_money, to_decimal

# Standard rate per ISO country code.
STANDARD_RATES = {
    "JP": Decimal("0.10"),
    "DE": Decimal("0.19"),
    "FR": Decimal("0.20"),
    "GB": Decimal("0.20"),
    "IT": Decimal("0.22"),
    "ES": Decimal("0.21"),
    "NL": Decimal("0.21"),
    "BE": Decimal("0.21"),
    "AT": Decimal("0.20"),
    "CH": Decimal("0.081"),
    "SE": Decimal("0.25"),
    "NO": Decimal("0.25"),
    "DK": Decimal("0.25"),
    "FI": Decimal("0.255"),
    "PL": Decimal("0.23"),
    "CZ": Decimal("0.21"),
    "HU": Decimal("0.27"),
    "IE": Decimal("0.23"),
    "PT": Decimal("0.23"),
    "GR": Decimal("0.24"),
    "AU": Decimal("0.10"),
    "NZ": Decimal("0.15"),
    "SG": Decimal("0.09"),
    "KR": Decimal("0.10"),
    "IN": Decimal("0.18"),
    "ZA": Decimal("0.15"),
    "BR": Decimal("0.17"),
    "MX": Decimal("0.16"),
    "AR": Decimal("0.21"),
    "CL": Decimal("0.19"),
    "CO": Decimal("0.19"),
    "IL": Decimal("0.18"),
    "AE": Decimal("0.05"),
    "SA": Decimal("0.15"),
    "TR": Decimal("0.20"),
    "CA": Decimal("0.05"),  # federal GST; provinces add their own below
}

# Reduced rate per (country, category).  Anything not listed falls back
# to the standard rate for that country.
REDUCED_RATES = {
    ("JP", "food"): Decimal("0.08"),
    ("JP", "newspaper"): Decimal("0.08"),
    ("DE", "food"): Decimal("0.07"),
    ("DE", "book"): Decimal("0.07"),
    ("FR", "food"): Decimal("0.055"),
    ("FR", "book"): Decimal("0.055"),
    ("GB", "food"): Decimal("0"),
    ("GB", "book"): Decimal("0"),
    ("GB", "children_clothing"): Decimal("0"),
    ("IT", "food"): Decimal("0.10"),
    ("ES", "food"): Decimal("0.10"),
    ("NL", "food"): Decimal("0.09"),
    ("CH", "food"): Decimal("0.026"),
    ("AU", "food"): Decimal("0"),
    ("SG", "financial"): Decimal("0"),
}

# Categories that are never taxed, in any country.
EXEMPT_CATEGORIES = frozenset({"charity", "medical", "education", "export"})

# US state sales-tax rates (state portion only).
US_STATE_RATES = {
    "AL": Decimal("0.04"), "AK": Decimal("0"), "AZ": Decimal("0.056"),
    "AR": Decimal("0.065"), "CA": Decimal("0.0725"), "CO": Decimal("0.029"),
    "CT": Decimal("0.0635"), "DE": Decimal("0"), "FL": Decimal("0.06"),
    "GA": Decimal("0.04"), "HI": Decimal("0.04"), "ID": Decimal("0.06"),
    "IL": Decimal("0.0625"), "IN": Decimal("0.07"), "IA": Decimal("0.06"),
    "KS": Decimal("0.065"), "KY": Decimal("0.06"), "LA": Decimal("0.0445"),
    "ME": Decimal("0.055"), "MD": Decimal("0.06"), "MA": Decimal("0.0625"),
    "MI": Decimal("0.06"), "MN": Decimal("0.06875"), "MS": Decimal("0.07"),
    "MO": Decimal("0.04225"), "MT": Decimal("0"), "NE": Decimal("0.055"),
    "NV": Decimal("0.0685"), "NH": Decimal("0"), "NJ": Decimal("0.06625"),
    "NM": Decimal("0.05"), "NY": Decimal("0.04"), "NC": Decimal("0.0475"),
    "ND": Decimal("0.05"), "OH": Decimal("0.0575"), "OK": Decimal("0.045"),
    "OR": Decimal("0"), "PA": Decimal("0.06"), "RI": Decimal("0.07"),
    "SC": Decimal("0.06"), "SD": Decimal("0.042"), "TN": Decimal("0.07"),
    "TX": Decimal("0.0625"), "UT": Decimal("0.061"), "VT": Decimal("0.06"),
    "VA": Decimal("0.053"), "WA": Decimal("0.065"), "WV": Decimal("0.06"),
    "WI": Decimal("0.05"), "WY": Decimal("0.04"), "DC": Decimal("0.06"),
}

# Canadian provincial additions on top of the 5% federal GST.
CA_PROVINCE_RATES = {
    "AB": Decimal("0"), "BC": Decimal("0.07"), "MB": Decimal("0.07"),
    "NB": Decimal("0.10"), "NL": Decimal("0.10"), "NS": Decimal("0.10"),
    "NT": Decimal("0"), "NU": Decimal("0"), "ON": Decimal("0.08"),
    "PE": Decimal("0.10"), "QC": Decimal("0.09975"), "SK": Decimal("0.06"),
    "YT": Decimal("0"),
}


class UnknownTaxJurisdictionError(ValueError):
    pass


def _normalize_country(country):
    if not isinstance(country, str) or len(country.strip()) != 2:
        raise UnknownTaxJurisdictionError(f"bad country code: {country!r}")
    return country.strip().upper()


def tax_rate_for(country, region=None, category="standard"):
    """Return the tax rate fraction for a sale.

    ``region`` is a US state or Canadian province code where relevant.
    Exempt categories always return zero.  Unknown jurisdictions raise
    :class:`UnknownTaxJurisdictionError` rather than silently taxing 0%.
    """
    country = _normalize_country(country)
    category = (category or "standard").strip().lower()
    if category in EXEMPT_CATEGORIES:
        return Decimal("0")
    if country == "US":
        if region is None:
            raise UnknownTaxJurisdictionError("US sales tax needs a state")
        state = region.strip().upper()
        if state not in US_STATE_RATES:
            raise UnknownTaxJurisdictionError(f"unknown US state: {region!r}")
        return US_STATE_RATES[state]
    if country not in STANDARD_RATES:
        raise UnknownTaxJurisdictionError(f"no tax table for {country!r}")
    rate = REDUCED_RATES.get((country, category), STANDARD_RATES[country])
    if country == "CA" and region is not None:
        province = region.strip().upper()
        if province not in CA_PROVINCE_RATES:
            raise UnknownTaxJurisdictionError(
                f"unknown Canadian province: {region!r}"
            )
        rate = rate + CA_PROVINCE_RATES[province]
    return rate


def calculate_tax(taxable_amount, currency, country, region=None,
                  category="standard"):
    """Tax owed on ``taxable_amount``, rounded to the minor unit."""
    taxable = to_decimal(taxable_amount)
    if taxable <= 0:
        return quantize_money(Decimal("0"), currency)
    rate = tax_rate_for(country, region=region, category=category)
    return quantize_money(taxable * rate, currency)


def tax_inclusive_split(gross_amount, currency, country, region=None,
                        category="standard"):
    """Split a tax-inclusive price into (net, tax)."""
    gross = quantize_money(gross_amount, currency)
    rate = tax_rate_for(country, region=region, category=category)
    if rate == 0:
        return gross, quantize_money(Decimal("0"), currency)
    net = quantize_money(gross / (Decimal(1) + rate), currency)
    return net, gross - net


@dataclass(frozen=True)
class TaxLine:
    description: str
    taxable_amount: Decimal
    rate: Decimal
    tax_amount: Decimal


def summarize_tax(lines, currency):
    """Group tax lines by rate; returns {rate: (taxable, tax)}."""
    summary = {}
    for line in lines:
        taxable, tax = summary.get(line.rate, (Decimal("0"), Decimal("0")))
        summary[line.rate] = (taxable + line.taxable_amount,
                              tax + line.tax_amount)
    return {
        rate: (quantize_money(taxable, currency), quantize_money(tax, currency))
        for rate, (taxable, tax) in sorted(summary.items())
    }


_VAT_PATTERNS = {
    "DE": re.compile(r"^DE\d{9}$"),
    "FR": re.compile(r"^FR[A-HJ-NP-Z0-9]{2}\d{9}$"),
    "GB": re.compile(r"^GB\d{9}$"),
    "IT": re.compile(r"^IT\d{11}$"),
    "ES": re.compile(r"^ES[A-Z0-9]\d{7}[A-Z0-9]$"),
    "NL": re.compile(r"^NL\d{9}B\d{2}$"),
    "JP": re.compile(r"^T\d{13}$"),
}


def is_valid_vat_id(country, vat_id):
    """Format check for a VAT / invoice registration number."""
    if not isinstance(vat_id, str):
        return False
    cleaned = vat_id.replace(" ", "").replace("-", "").upper()
    pattern = _VAT_PATTERNS.get(_normalize_country(country))
    if pattern is None:
        # No specific format known; accept a plausible alphanumeric id.
        return bool(re.fullmatch(r"[A-Z0-9]{6,20}", cleaned))
    return bool(pattern.match(cleaned))


def countries_with_tax_table():
    return sorted(STANDARD_RATES) + ["US"]
