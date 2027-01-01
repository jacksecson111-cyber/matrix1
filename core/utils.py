from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone


def company_today(company):
    """Return the current calendar date in the company's configured IANA timezone."""
    timezone_name = getattr(company, "timezone", None)
    try:
        tz = ZoneInfo(timezone_name) if timezone_name else timezone.get_current_timezone()
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        # Invalid legacy settings should not crash financial workflows; fall back
        # to Django's configured timezone until the company setting is corrected.
        tz = timezone.get_current_timezone()
    return timezone.localdate(timezone=tz)
