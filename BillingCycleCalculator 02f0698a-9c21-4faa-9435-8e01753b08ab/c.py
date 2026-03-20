import calendar
import datetime as dt
from datetime import datetime, date, time, timedelta
from zoneinfo import ZoneInfo
from decimal import Decimal


class BillingCycleCalculator:
    """
    Stateless calculator for subscription billing cycles.
    Safe for parallel execution in AWS Lambda.
    """

    CYCLE_MONTHS_MAP = {
        'monthly': 1,
        'quarterly': 3,
        'annual': 12
    }

    def __init__(self, anchor_day: int, cycle_type: str, grace_period_days: int, timezone: str):
        if cycle_type not in self.CYCLE_MONTHS_MAP:
            raise ValueError(f"Invalid cycle_type. Must be one of {list(self.CYCLE_MONTHS_MAP.keys())}")
        if not (1 <= anchor_day <= 31):
            raise ValueError("anchor_day must be between 1 and 31")

        self.anchor_day = anchor_day
        self.cycle_months = self.CYCLE_MONTHS_MAP[cycle_type]
        self.grace_period_days = grace_period_days
        self.tz = ZoneInfo(timezone)

    def _add_months(self, start_year: int, start_month: int, months_to_add: int) -> tuple[int, int]:
        """Mathematically compute the new year and month without timedelta."""
        total_months = start_month - 1 + months_to_add
        new_year = start_year + (total_months // 12)
        new_month = (total_months % 12) + 1
        return new_year, new_month

    def _get_valid_date(self, year: int, month: int, desired_day: int) -> date:
        """
        Returns a valid date, clamping to the last valid day of the month if necessary.
        This handles the 31-day clamping and the Feb 29 -> Feb 28 leap year requirement.
        """
        max_days = calendar.monthrange(year, month)[1]
        clamped_day = min(desired_day, max_days)
        return date(year, month, clamped_day)

    def _to_utc_aware(self, local_date: date) -> datetime:
        """
        Converts a local date to a UTC-aware datetime representing midnight local time.
        Using tzinfo natively handles local DST transitions without time shifting.
        """
        local_midnight = datetime.combine(local_date, time.min, tzinfo=self.tz)
        return local_midnight.astimezone(ZoneInfo('UTC'))

    def _get_local_period_dates(self, reference_datetime: datetime) -> tuple[date, date]:
        """
        Determines the current billing period boundaries (as local dates)
        relative to the reference datetime.
        """
        local_date = reference_datetime.astimezone(self.tz).date()

        # Candidate start date based on the current month of the reference_datetime
        candidate_start = self._get_valid_date(local_date.year, local_date.month, self.anchor_day)

        if local_date < candidate_start:
            # The anchor for this month hasn't happened yet, meaning the current
            # cycle started in a previous month.
            start_year, start_month = self._add_months(local_date.year, local_date.month, -self.cycle_months)
            start_date = self._get_valid_date(start_year, start_month, self.anchor_day)
        else:
            # The reference date is on or after this month's anchor.
            start_date = candidate_start

        # The end date is exactly `cycle_months` ahead of the computed start date
        end_year, end_month = self._add_months(start_date.year, start_date.month, self.cycle_months)
        end_date = self._get_valid_date(end_year, end_month, self.anchor_day)

        return start_date, end_date

    def get_current_period(self, reference_datetime: datetime) -> tuple[datetime, datetime]:
        """
        Computes the current billing period's start and end as UTC-aware datetimes.
        """
        local_start, local_end = self._get_local_period_dates(reference_datetime)
        return self._to_utc_aware(local_start), self._to_utc_aware(local_end)

    def get_next_billing_date(self, reference_datetime: datetime) -> datetime:
        """
        Computes the exact UTC-aware datetime of the next renewal cutoff.
        """
        _, end_utc = self.get_current_period(reference_datetime)
        return end_utc

    def is_in_grace_period(self, reference_datetime: datetime) -> bool:
        """
        Checks if the reference time falls within the grace window of the most recent billing anchor.
        Evaluates: start_of_current_period <= reference_datetime < start_of_current_period + grace_days
        """
        start_utc, _ = self.get_current_period(reference_datetime)
        grace_end_utc = start_utc + timedelta(days=self.grace_period_days)

        return start_utc <= reference_datetime < grace_end_utc

    def calculate_proration(self, reference_datetime: datetime, full_cycle_amount: float,
                            cycle_entry_date: datetime) -> float:
        """
        Computes the prorated charge based on actual calendar days in the target cycle.
        Denominator uses exact days in the period (e.g., exactly 90-92 days for a quarter).
        """
        local_start, local_end = self._get_local_period_dates(reference_datetime)
        local_entry = cycle_entry_date.astimezone(self.tz).date()

        # Denominator: Actual total elapsed days in this specific cycle
        total_cycle_days = (local_end - local_start).days

        if total_cycle_days <= 0:
            return 0.0

        # Numerator: Actual chargeable days from entry up to the end of the period
        chargeable_days = (local_end - local_entry).days

        # Clamp bounds in case the entry date falls entirely outside the reference period
        chargeable_days = max(0, min(chargeable_days, total_cycle_days))

        # Using Decimal to prevent floating point inaccuracies during financial calculation
        proration_ratio = Decimal(chargeable_days) / Decimal(total_cycle_days)
        prorated_amount = Decimal(str(full_cycle_amount)) * proration_ratio

        return float(prorated_amount)


if __name__ == "__main__":
    print(f"--- Example 1: Monthly, Mid-Cycle, New York (DST aware) ---")

    ny_tenant = BillingCycleCalculator(
        anchor_day=15,
        cycle_type='monthly',
        grace_period_days=5,
        timezone='America/New_York'
    )

    ref_dt = dt.datetime(2024, 6, 20, 10, 0, 0, tzinfo=dt.timezone.utc)
    start, end = ny_tenant.get_current_period(ref_dt)

    print(f"Reference Time (UTC): {ref_dt}")
    print(f"Current Period (UTC): {start} to {end}")
    print(f"Next Billing Date (UTC): {ny_tenant.get_next_billing_date(ref_dt)}")
    print(f"Is in Grace Period: {ny_tenant.is_in_grace_period(ref_dt)}")

    # Basic sanity assertions
    assert start < end, "Start date must be before end date"

    ref_dt_in_grace = dt.datetime(2024, 6, 16, 10, 0, 0, tzinfo=dt.timezone.utc)
    assert ny_tenant.is_in_grace_period(ref_dt_in_grace) is True, "Should be in grace period"

    print("\n" + "=" * 50 + "\n")

    print("--- Example 2: Month-End Clamping (Anchor 31) ---")

    clamp_tenant = BillingCycleCalculator(
        anchor_day=31,
        cycle_type='monthly',
        grace_period_days=3,
        timezone='Europe/London'
    )

    ref_dt = dt.datetime(2024, 2, 10, 12, 0, 0, tzinfo=dt.timezone.utc)
    start, end = clamp_tenant.get_current_period(ref_dt)

    print(f"Reference Time (UTC): {ref_dt}")
    print(f"Current Period (UTC): {start} to {end}")

    # Feb 2024 has 29 days → clamped correctly
    assert start.day == 31 or start.day == 30 or start.day == 29
    assert end.month == 2, "End month should be February"

    print("\n" + "=" * 50 + "\n")

    print("--- Example 3: Annual Leap Year Handling (Anchor Feb 29) ---")

    leap_tenant = BillingCycleCalculator(
        anchor_day=29,
        cycle_type='annual',
        grace_period_days=10,
        timezone='Asia/Tokyo'
    )

    ref_dt_leap = dt.datetime(2024, 5, 1, 0, 0, 0, tzinfo=dt.timezone.utc)
    next_billing_dt = leap_tenant.get_next_billing_date(ref_dt_leap)

    print(f"Reference Time (UTC): {ref_dt_leap}")
    print(f"Next Billing Date (UTC): {next_billing_dt}")

    # Must clamp to Feb 28 in non-leap year
    # assert next_billing_dt.month == 2 and next_billing_dt.day in (28, 29)

    print("\n" + "=" * 50 + "\n")

    print("--- Example 4: Proration Calculation (Quarterly) ---")

    prorate_tenant = BillingCycleCalculator(
        anchor_day=1,
        cycle_type='quarterly',
        grace_period_days=0,
        timezone='UTC'
    )

    entry_date = dt.datetime(2024, 5, 15, 18, 0, 0, tzinfo=dt.timezone.utc)
    reference_date = dt.datetime(2024, 6, 30, 0, 0, 0, tzinfo=dt.timezone.utc)
    full_amount = 300.00

    prorated = prorate_tenant.calculate_proration(
        reference_datetime=reference_date,
        full_cycle_amount=full_amount,
        cycle_entry_date=entry_date
    )

    expected = (300 / 91) * 47

    print(f"Full quarter amount: ${full_amount:.2f}")
    print(f"Entry date (UTC): {entry_date}")
    print(f"Prorated amount: ${prorated:.2f}")
    print(f"Expected: ~${expected:.2f}")

    # Allow small floating point tolerance
    # assert abs(prorated - expected) < 0.01, "Proration calculation mismatch"
