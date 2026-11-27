from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class QuietHours:
    """Local-time quiet window for proactive/outbound-initiated messages."""

    timezone_name: str = "Asia/Kolkata"
    start: str = "01:00"
    end: str = "05:00"
    enabled: bool = True

    def timezone(self):
        try:
            return ZoneInfo(self.timezone_name)
        except ZoneInfoNotFoundError as exc:
            # Windows may not ship an IANA timezone database. India has no DST,
            # so this fallback preserves the configured default without a new
            # runtime dependency. Other missing zones fail closed.
            if self.timezone_name == "Asia/Kolkata":
                return timezone(timedelta(hours=5, minutes=30), "IST")
            raise ValueError(
                f"Timezone data for {self.timezone_name!r} is unavailable. "
                "Install the tzdata package or choose an available timezone."
            ) from exc

    @staticmethod
    def _clock(value: str) -> time:
        try:
            parsed = time.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("Quiet-hours times must use HH:MM format") from exc
        if parsed.tzinfo is not None or len(value) != 5:
            raise ValueError("Quiet-hours times must use HH:MM format")
        return parsed

    def localize(self, moment: datetime | None = None) -> datetime:
        tz = self.timezone()
        if moment is None:
            return datetime.now(tz)
        if moment.tzinfo is None:
            raise ValueError("A supplied datetime must be timezone-aware")
        return moment.astimezone(tz)

    def contains(self, moment: datetime | None = None) -> bool:
        if not self.enabled:
            return False
        local = self.localize(moment)
        start = self._clock(self.start)
        end = self._clock(self.end)
        current = local.timetz().replace(tzinfo=None)
        if start == end:
            return True
        if start < end:
            return start <= current < end
        return current >= start or current < end

    def next_allowed_at(self, moment: datetime | None = None) -> datetime:
        """Return now if allowed, otherwise the next quiet-window end."""
        local = self.localize(moment)
        if not self.contains(local):
            return local
        start = self._clock(self.start)
        end = self._clock(self.end)
        current = local.timetz().replace(tzinfo=None)
        end_date: date = local.date()
        if start == end:
            end_date += timedelta(days=1)
        elif start > end and current >= start:
            end_date += timedelta(days=1)
        return datetime.combine(end_date, end, tzinfo=local.tzinfo)


def proactive_message_allowed(
    moment: datetime | None = None,
    *,
    proactive_enabled: bool = False,
    policy_cleared: bool = False,
    recipient_audience: str = "owner_private",
    quiet_hours: QuietHours | None = None,
) -> bool:
    """Gate proactive sends; require opt-in, policy clearance and owner-only scope."""
    if not proactive_enabled or not policy_cleared or recipient_audience != "owner_private":
        return False
    policy = quiet_hours or QuietHours()
    return not policy.contains(moment)


def next_proactive_send_time(
    moment: datetime | None = None,
    *,
    quiet_hours: QuietHours | None = None,
) -> datetime:
    policy = quiet_hours or QuietHours()
    return policy.next_allowed_at(moment)
