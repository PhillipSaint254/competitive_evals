import datetime
import calendar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Tuple


class BillingCycleCalculator:
    """
    Calculates billing cycle dates and amounts for a single tenant.

    This class is designed to be stateless and deterministic. All calculations
    are performed in the tenant's local timezone to handle DST transitions
    correctly, with final datetime objects returned in UTC.

    Key Assumptions:
    - 'quarterly' cycles are aligned with calendar quarters (Jan, Apr, Jul, Oct).
    - 'annual' cycles are aligned with the calendar year (starting in January).
    - The `anchor_day` is clamped to the last day of the relevant month if
      the month has fewer days (e.g., anchor 31 becomes 28 in a non-leap Feb).
    """

    VALID_CYCLES = {'monthly', 'quarterly', 'annual'}

    def __init__(
            self,
            anchor_day: int,
            cycle_type: str,
            grace_period_days: int,
            timezone: str,
    ):
        """
        Initializes the calculator with tenant-specific billing settings.

        Args:
            anchor_day: The day of the month for billing (1-31).
            cycle_type: 'monthly', 'quarterly', or 'annual'.
            grace_period_days: Number of days after a cycle ends before
                               the account is considered delinquent.
            timezone: An IANA timezone string (e.g., 'America/New_York').
        """
        if not 1 <= anchor_day <= 31:
            raise ValueError("anchor_day must be between 1 and 31.")
        if cycle_type not in self.VALID_CYCLES:
            raise ValueError(f"cycle_type must be one of {self.VALID_CYCLES}.")
        if grace_period_days < 0:
            raise ValueError("grace_period_days cannot be negative.")

        self.anchor_day = anchor_day
        self.cycle_type = cycle_type
        self.grace_period_days = grace_period_days
        try:
            self.tz = ZoneInfo(timezone)
        except ZoneInfoNotFoundError:
            raise ValueError(f"Invalid IANA timezone string: {timezone}")

        self._months_in_cycle = {
            'monthly': 1, 'quarterly': 3, 'annual': 12
        }[self.cycle_type]

    def _get_clamped_day(self, year: int, month: int) -> int:
        """Returns the anchor day, clamped to the actual number of days in the month."""
        _, last_day_of_month = calendar.monthrange(year, month)
        return min(self.anchor_day, last_day_of_month)

    def _add_months(self, start_date: datetime.date, months: int) -> datetime.date:
        """
        Adds a number of months to a date, handling month-end clamping and
        the Feb 29 leap year rule for annual cycles.
        """
        month = start_date.month - 1 + months
        year = start_date.year + month // 12
        month = month % 12 + 1

        # Handle the specific "Feb 29 on annual cycle" rule
        if start_date.month == 2 and start_date.day == 29 and months % 12 == 0:
            # If the target year is not a leap year, clamp to Feb 28
            if not calendar.isleap(year):
                day = 28
            else:
                day = 29
        else:
            # Standard clamping for all other cases
            day = min(start_date.day, calendar.monthrange(year, month)[1])

        return datetime.date(year, month, day)

    def _get_period_local_dates(self, local_date: datetime.date) -> Tuple[datetime.date, datetime.date]:
        """
        Calculates the start and end date of the billing period containing the given local date.

        Returns:
            A tuple of (start_date, end_date) as naive date objects in the tenant's timezone.
        """
        # Determine the base month and year for the cycle start
        if self.cycle_type == 'monthly':
            base_month, base_year = local_date.month, local_date.year
        elif self.cycle_type == 'quarterly':
            base_month = 3 * ((local_date.month - 1) // 3) + 1
            base_year = local_date.year
        else:  # annual
            base_month = 1
            base_year = local_date.year

        # Check if the reference date falls before this cycle's anchor date
        clamped_day = self._get_clamped_day(base_year, base_month)
        candidate_start_date = datetime.date(base_year, base_month, clamped_day)

        if local_date >= candidate_start_date:
            start_date = candidate_start_date
        else:
            # The date is in the previous cycle. We calculate the previous cycle's start.
            # A reliable way is to find the cycle for a date guaranteed to be in the past.
            prev_cycle_ref_date = candidate_start_date - datetime.timedelta(days=1)
            if self.cycle_type == 'monthly':
                start_month, start_year = prev_cycle_ref_date.month, prev_cycle_ref_date.year
            elif self.cycle_type == 'quarterly':
                start_month = 3 * ((prev_cycle_ref_date.month - 1) // 3) + 1
                start_year = prev_cycle_ref_date.year
            else:  # annual
                start_month = 1
                start_year = prev_cycle_ref_date.year

            clamped_day = self._get_clamped_day(start_year, start_month)
            start_date = datetime.date(start_year, start_month, clamped_day)

        # The end date is one day before the start of the next cycle
        next_cycle_start_date = self._add_months(start_date, self._months_in_cycle)
        end_date = next_cycle_start_date - datetime.timedelta(days=1)

        return start_date, end_date

    def get_current_period(self, reference_dt: datetime.datetime) -> Tuple[datetime.datetime, datetime.datetime]:
        """
        Computes the current billing period's start and end times in UTC.

        The period starts at 00:00:00 on the start date in the tenant's
        timezone and ends at 23:59:59.999999 on the end date.

        Args:
            reference_dt: A timezone-aware datetime (ideally UTC) to use as 'now'.

        Returns:
            A tuple (period_start_utc, period_end_utc).
        """
        local_date = reference_dt.astimezone(self.tz).date()
        start_date, end_date = self._get_period_local_dates(local_date)

        # Period starts at the beginning of the start_date in local time
        start_local = datetime.datetime.combine(start_date, datetime.time.min, tzinfo=self.tz)

        # Period ends at the end of the end_date. To handle DST safely,
        # we find the start of the *next* day and subtract one microsecond.
        next_day = end_date + datetime.timedelta(days=1)
        end_local_exclusive = datetime.datetime.combine(next_day, datetime.time.min, tzinfo=self.tz)
        end_local_inclusive = end_local_exclusive - datetime.timedelta(microseconds=1)

        return (
            start_local.astimezone(datetime.timezone.utc),
            end_local_inclusive.astimezone(datetime.timezone.utc)
        )

    def get_next_billing_date(self, reference_dt: datetime.datetime) -> datetime.datetime:
        """
        Computes the next billing date (the start of the next cycle) in UTC.

        Args:
            reference_dt: A timezone-aware datetime (ideally UTC) to use as 'now'.

        Returns:
            A UTC-aware datetime representing the start of the next billing period.
        """
        local_date = reference_dt.astimezone(self.tz).date()
        current_start_date, _ = self._get_period_local_dates(local_date)

        next_start_date = self._add_months(current_start_date, self._months_in_cycle)
        next_billing_dt_local = datetime.datetime.combine(next_start_date, datetime.time.min, tzinfo=self.tz)

        return next_billing_dt_local.astimezone(datetime.timezone.utc)

    def is_in_grace_period(self, reference_dt: datetime.datetime) -> bool:
        """
        Checks if the account is currently within its grace period.

        The grace period begins immediately after the current billing period ends.

        Args:
            reference_dt: A timezone-aware datetime (ideally UTC) to use as 'now'.

        Returns:
            True if the reference_dt is within the grace period, False otherwise.
        """
        if self.grace_period_days == 0:
            return False

        local_dt = reference_dt.astimezone(self.tz)

        # We need the period that *ended* before now.
        # So we find the period for a date before the last renewal might have happened.
        # A safe reference is a date far enough in the past to be in the previous cycle.
        # E.g., reference_dt minus (cycle_length + grace_period).
        # A simpler way: The grace period follows the renewal date. The next renewal date is also the end of the current period.
        next_billing_dt = self.get_next_billing_date(reference_dt)
        period_end_dt_exclusive = next_billing_dt.astimezone(self.tz)

        # The grace period started when the *previous* period ended.
        # Find the start of the period containing our reference_dt
        current_start_date, _ = self._get_period_local_dates(local_dt.date())
        period_end_date = self._add_months(current_start_date, self._months_in_cycle)
        period_end_local_exclusive = datetime.datetime.combine(period_end_date, datetime.time.min, tzinfo=self.tz)

        # If the reference time is *after* the current period ends, we might be in grace.
        # So we need to evaluate the *previous* period's grace window.
        if local_dt >= period_end_local_exclusive:
            grace_start = period_end_local_exclusive
            grace_end = grace_start + datetime.timedelta(days=self.grace_period_days)
            return grace_start <= local_dt < grace_end

        return False

    def calculate_proration(self, full_cycle_amount: float, entry_dt: datetime.datetime) -> float:
        """
        Calculates the prorated charge for a partial period.

        Proration is based on the actual number of days in the specific cycle.

        Args:
            full_cycle_amount: The cost for one full billing cycle.
            entry_dt: The UTC-aware datetime when the subscription started or changed.

        Returns:
            The prorated amount to be charged.
        """
        local_entry_date = entry_dt.astimezone(self.tz).date()

        # Find the billing cycle that the entry date falls into
        start_date, end_date = self._get_period_local_dates(local_entry_date)

        total_days_in_cycle = (end_date - start_date).days + 1

        # The user is active from the entry date until the end of the cycle
        # If the user entered before the cycle started, they are active the whole cycle.
        effective_start_date = max(start_date, local_entry_date)

        days_active = (end_date - effective_start_date).days + 1

        if days_active <= 0 or total_days_in_cycle <= 0:
            return 0.0

        proration_factor = days_active / total_days_in_cycle
        return round(full_cycle_amount * proration_factor, 2)


# --- Demonstration ---
if __name__ == "__main__":
    utc_now = datetime.datetime.now(datetime.timezone.utc)

    print(f"--- Example 1: Monthly, Mid-Cycle, New York (DST aware) ---")
    # A tenant in NY, which is in DST in June.
    # Anchor day 15, monthly cycle.
    ny_tenant = BillingCycleCalculator(
        anchor_day=15,
        cycle_type='monthly',
        grace_period_days=5,
        timezone='America/New_York'
    )
    # Reference time is June 20, 2024. Current cycle should be June 15 - July 14.
    ref_dt = datetime.datetime(2024, 6, 20, 10, 0, 0, tzinfo=datetime.timezone.utc)
    start, end = ny_tenant.get_current_period(ref_dt)
    print(f"Reference Time (UTC): {ref_dt}")
    print(f"Current Period (UTC): {start} to {end}")
    print(f"Next Billing Date (UTC): {ny_tenant.get_next_billing_date(ref_dt)}")
    print(f"Is in Grace Period: {ny_tenant.is_in_grace_period(ref_dt)}")

    # Test grace period
    ref_dt_in_grace = datetime.datetime(2024, 7, 16, 10, 0, 0, tzinfo=datetime.timezone.utc)
    print(f"\nTesting Grace Period for ref time {ref_dt_in_grace}")
    print(f"Is in Grace Period: {ny_tenant.is_in_grace_period(ref_dt_in_grace)}")

    print("\n" + "=" * 50 + "\n")

    print("--- Example 2: Month-End Clamping (Anchor 31) ---")
    # Anchor day 31, monthly. Check for February.
    clamp_tenant = BillingCycleCalculator(
        anchor_day=31,
        cycle_type='monthly',
        grace_period_days=3,
        timezone='Europe/London'
    )
    # Ref time is Feb 10, 2024. Period should be Jan 31 - Feb 29.
    ref_dt = datetime.datetime(2024, 2, 10, 12, 0, 0, tzinfo=datetime.timezone.utc)
    start, end = clamp_tenant.get_current_period(ref_dt)
    print(f"Reference Time (UTC): {ref_dt}")
    print(f"Current Period (UTC): {start} to {end}")
    print(f"Next Billing Date (UTC): {clamp_tenant.get_next_billing_date(ref_dt)}")

    print("\n" + "=" * 50 + "\n")

    print("--- Example 3: Annual Leap Year Handling (Anchor Feb 29) ---")
    # Anchor on Feb 29, annual cycle.
    leap_tenant = BillingCycleCalculator(
        anchor_day=29,
        cycle_type='annual',
        grace_period_days=10,
        timezone='Asia/Tokyo'
    )
    # Reference is in a leap year (2024). Next billing date should be Feb 28, 2025.
    ref_dt_leap = datetime.datetime(2024, 5, 1, 0, 0, 0, tzinfo=datetime.timezone.utc)
    next_billing_dt = leap_tenant.get_next_billing_date(ref_dt_leap)
    print(f"Reference Time (UTC): {ref_dt_leap} (in a leap year)")
    print(f"Next Billing Date should be Feb 28 in non-leap year...")
    print(f"Next Billing Date (UTC): {next_billing_dt}")
    assert next_billing_dt.day == 28 and next_billing_dt.month == 2

    print("\n" + "=" * 50 + "\n")

    print("--- Example 4: Proration Calculation (Quarterly) ---")
    # Quarterly cycle, anchor day 1. Cycle is Apr 1 - Jun 30 (91 days).
    # User joins on May 15. They should be billed for 47 days.
    prorate_tenant = BillingCycleCalculator(
        anchor_day=1,
        cycle_type='quarterly',
        grace_period_days=0,
        timezone='UTC'
    )
    entry_date = datetime.datetime(2024, 5, 15, 18, 0, 0, tzinfo=datetime.timezone.utc)
    full_amount = 300.00
    prorated = prorate_tenant.calculate_proration(full_amount, entry_date)
    # Days in Q2 2024: April (30) + May (31) + June (30) = 91 days.
    # Days active: May 15-31 (17) + June 1-30 (30) = 47 days.
    # Expected: (300 / 91) * 47 = 154.945...
    print(f"Full quarter amount: ${full_amount:.2f}")
    print(f"Entry date (UTC): {entry_date}")
    print(f"Prorated amount: ${prorated:.2f}")
    print(f"Expected: ~${(300 / 91) * 47:.2f}")
