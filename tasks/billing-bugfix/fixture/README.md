# Subscription Billing Service — Specification

This document is the authoritative definition of correct behaviour for
the `billing` package. Where code and this document disagree, this
document wins. Amounts are always `decimal.Decimal`; floats are
rejected at the boundary.

## Money and rounding (`billing/money.py`)

- Each currency has a minor unit: USD/EUR/etc. 2 decimal places,
  JPY/KRW/VND/CLP/ISK 0 places, KWD/BHD/OMR 3 places.
- **All monetary rounding is ROUND_HALF_UP** (ties go away from zero),
  applied whenever an amount is stored, taxed, discounted, prorated
  or presented. Examples:
  - USD `1.005` → `1.01`; USD `1.015` → `1.02`; USD `2.675` → `2.68`
  - USD `-1.005` → `-1.01`
  - JPY `1234.5` → `1235`; JPY `1233.5` → `1234`
  - KWD `1.0005` → `1.001`
- `Money` arithmetic refuses to mix currencies. `format_money` renders
  e.g. `$1,234.56`, `¥1,235`, `-$1.00`.
- `allocate(amount, ratios, currency)` splits an amount so the parts
  sum **exactly** to the original (largest-remainder method).

## Tax (`billing/tax.py`)

- Standard rates are per country (JP 10%, DE 19%, FR/GB 20%, …).
  Reduced rates apply to specific (country, category) pairs, e.g.
  JP food 8%, DE book 7%. Charity/medical/education/export are exempt.
- US tax needs a state; CA adds the provincial rate to federal GST.
- Unknown jurisdictions raise an error instead of silently taxing 0%.
- Tax amounts are rounded HALF_UP to the minor unit like all money.

## Billing periods, anchors, proration (`billing/dates.py`)

- A billing period is the half-open interval `[start, end)` of whole
  days. Jan 1 → Feb 1 is 31 days.
- Every subscription remembers an **anchor day** (1–31), the day of
  month it renews on. `next_billing_date(current_start, anchor_day)`
  returns the same anchor day next month, clamped to the month's last
  day when the month is shorter — and the month after that returns to
  the anchor day. The anchor must not drift:
  - anchor 31: Jan 31 → Feb 28 → **Mar 31** → Apr 30 → **May 31**
  - anchor 31 in a leap year: Jan 31 → Feb 29 → Mar 31
  - anchor 30: Jan 30 → Feb 28 → **Mar 30**
- `add_months(date, n)` simply clamps (Jan 31 + 1 month = Feb 28);
  anchor preservation is `next_billing_date`'s job, using the
  `anchor_day` argument rather than the current start's day.
- **Proration**: when a plan changes effective at the start of
  `change_date`, the change day itself is billed under the *new* plan.
  The credited (unused) share of the old plan therefore covers
  `change_date` through the day before `period_end`:
  `remaining_days = (period_end - change_date).days`, and
  `prorate_amount = amount * remaining_days / total_days`, rounded
  HALF_UP. Examples for a 31-day period Jan 1 → Feb 1 at $31.00:
  - change on Jan 1 → credit $31.00 (whole period unused)
  - change on Jan 16 → credit $16.00 (Jan 16–31, 16 days)
  - change on Jan 31 → credit $1.00 (1 day)
  - change on Feb 1 → credit $0.00
- `prorated_charge` for the new plan uses the same remaining-days
  count, so credit and charge always cover the same days.

## Time zones (`billing/dates.py`)

- The built-in table lists standard and daylight-saving offsets.
  **DST offsets apply while DST is in effect**: US-rule zones from the
  second Sunday of March until the first Sunday of November, EU-rule
  zones from the last Sunday of March until the last Sunday of
  October. The window is by local date: DST is in effect on the start
  date and no longer in effect on the end date.
- Examples: `America/New_York` is UTC−5 in January and **UTC−4 in
  July**; `Europe/London` is UTC+0 in January and **UTC+1 in July**;
  `Europe/Berlin` is UTC+1 / **UTC+2**; `Asia/Tokyo` is UTC+9 all year;
  `America/Phoenix` never observes DST (UTC−7 all year).
- `local_to_utc` subtracts the offset in effect; `utc_to_local` adds
  it. A July noon in New York is 16:00 UTC, not 17:00 UTC.

## Plans (`billing/plans.py`)

- Monthly price includes `included_seats`; extra seats cost
  `extra_seat_price` each. Seat counts outside 1..`max_seats` raise.
- Annual billing charges 10 monthly payments. Effective monthly price
  of an annual plan is the annual total divided by 12.
- Plan changes: a change to an equal-or-higher monthly seat price is
  an immediate prorated upgrade; a cheaper plan takes effect next
  period.

## Coupons (`billing/coupons.py`)

- Exactly one of `percent_off` / `amount_off` is set. Percent discounts
  are rounded HALF_UP; a discount never exceeds the subtotal.
- **Validity window is inclusive on both ends**: a coupon with
  `starts_on = 2026-03-01` and `expires_on = 2026-03-31` is valid on
  Mar 1 *and* on Mar 31, and invalid on Feb 28 and Apr 1. "Expires on
  Mar 31" means the customer can still use it on Mar 31.
- `max_redemptions` is a hard cap: once `times_redeemed` reaches it,
  further redemption raises `CouponError` with reason `exhausted`.
  Other rejection reasons: `not_found`, `not_started`, `expired`,
  `plan_mismatch`, `currency_mismatch`, `below_minimum`.
- Codes are case-insensitive and stored upper-case.

## Subscription lifecycle (`billing/subscriptions.py`)

Allowed transitions (anything else raises `InvalidTransitionError`):

| from       | to                              |
|------------|---------------------------------|
| incomplete | trialing, active, canceled      |
| trialing   | active, canceled                |
| active     | past_due, paused, canceled      |
| past_due   | **active**, paused, canceled    |
| paused     | active, canceled                |
| canceled   | *(terminal — no transitions)*   |

- In particular, a successful payment retry moves `past_due` back to
  `active` (`recover_payment`), and a `canceled` subscription can
  never be reactivated in place — a returning customer gets a new
  subscription. `resume` only works from `paused`.
- `cancel(at_period_end=True)` on an active/past_due subscription only
  sets `cancel_at_period_end`; it stays in its current status until
  `process_period_end` runs at the period end. Trialing subscriptions
  cancel immediately. `cancel(at_period_end=False)` cancels now.
- `past_due` keeps entitlement for a 7-day grace period
  (`past_due_since + 7 days`, inclusive); after that
  `cancel_overdue` cancels it.
- Renewal (`process_period_end`) rolls the period using the anchor
  day, so month-end anchors do not drift (see above).

## Invoices, credits, idempotency (`billing/invoices.py`)

Invoice totals are computed in exactly this order:

1. `subtotal` = sum of line amounts
2. minus coupon `discount` (capped at the subtotal)
3. minus account `credits` applied (capped at what remains after the
   discount). **Credits reduce the taxable amount** — they are a price
   reduction granted by us, not a payment method.
4. `taxable` = subtotal − discount − credits (never below zero)
5. `tax` = tax rate × taxable, rounded HALF_UP
6. `total` = taxable + tax (never below zero)

Worked example: subtotal $100.00, discount $10.00, credits $20.00,
tax rate 10% → taxable $70.00, tax $7.00, **total $77.00**.
(Applying credits after tax would give $79.00 and is wrong.)

- Invoice states: draft → open (finalize, stamps issue/due dates,
  default terms 30 days) → paid (payments cover the total) or void.
  A paid invoice cannot be voided; a void/draft invoice cannot be
  paid. Partial payments leave the invoice open with `amount_due`
  reduced. Overdue = open, past `due_on`, with money still due.
  Late fee is 1.5%/month on the overdue balance, prorated by day
  (days overdue / 30).
- **Idempotency**: `InvoiceStore.create_invoice` with an
  idempotency key returns the original invoice for the same customer
  on retry, even if the retried payload differs; the same key under a
  different customer is a different invoice. `InvoiceStore.charge`
  with an idempotency key likewise returns the original payment on
  retry and must not record a second payment or charge twice. Keys
  are scoped per store.
- `CreditLedger` tracks per-customer, per-currency credit balances;
  `apply` spends at most the available balance.

## Validation and reports

- `validation.py`: email shape, `cus_`/`sub_` id prefixes, idempotency
  keys (8–128 chars, alphanumerics plus `-`/`_`), postal codes for
  JP/US/CA/GB/DE/FR/AU/KR, Luhn check, card brand/masking/expiry.
- `reports.py`: MRR counts active + past_due subscriptions only
  (annual plans normalised to monthly), revenue groups paid invoices
  by issue month, aging buckets group open receivables by days past
  due (current / 1–30 / 31–60 / 61–90 / 90+), churn and trial
  conversion are fractions rounded to 4 decimal places.
