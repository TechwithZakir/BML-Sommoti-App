"""Working time in Bangladesh Standard Time (UTC+6, no daylight saving).

Policy 2.4 and 8.5: Friday is the weekly holiday; public holidays come from
Sommoti's holiday calendar, which HR maintains. All instants are timezone-aware
UTC datetimes; dates are 'YYYY-MM-DD' strings of the BST calendar day.
"""

from datetime import date, datetime, timedelta, timezone

BST = timezone(timedelta(hours=6))
UTC = timezone.utc


def bst_date(at: datetime) -> str:
	return at.astimezone(BST).date().isoformat()


def bst_instant(day: str, hh: int = 0, mm: int = 0, ss: int = 0) -> datetime:
	d = date.fromisoformat(day)
	return datetime(d.year, d.month, d.day, hh, mm, ss, tzinfo=BST).astimezone(UTC)


def _add_days(day: str, n: int) -> str:
	return (date.fromisoformat(day) + timedelta(days=n)).isoformat()


def is_working_day(day: str, holidays: set[str]) -> bool:
	return date.fromisoformat(day).weekday() != 4 and day not in holidays  # 4 = Friday


def nth_working_day_after(day: str, n: int, holidays: set[str]) -> str:
	d, left = day, n
	while left > 0:
		d = _add_days(d, 1)
		if is_working_day(d, holidays):
			left -= 1
	return d


def nth_working_day_before(day: str, n: int, holidays: set[str]) -> str:
	d, left = day, n
	while left > 0:
		d = _add_days(d, -1)
		if is_working_day(d, holidays):
			left -= 1
	return d


def _end_of_day(day: str) -> datetime:
	return bst_instant(day, 23, 59, 0)


def add_window_hours(start: datetime, hours: float) -> datetime:
	"""Adds clock hours counted only between 09:00 and 21:00 BST, any day (fast-track, CPCM D14)."""
	t = start
	left = timedelta(hours=hours)
	for _ in range(400):
		if left <= timedelta(0):
			break
		day = bst_date(t)
		opens, closes = bst_instant(day, 9), bst_instant(day, 21)
		if t < opens:
			t = opens
		if t >= closes:
			t = bst_instant(_add_days(day, 1), 9)
			continue
		take = min(left, closes - t)
		t += take
		left -= take
	return t


def step_clock(opened_at: datetime, sla: dict, holidays: set[str], decide_by: datetime | None = None) -> dict:
	"""Due, reminder and escalation instants for a step (policy 8.5). Never used to auto-decide."""
	if sla["code"] == "promotion":
		start = bst_date(decide_by) if decide_by else nth_working_day_after(bst_date(opened_at), 5, holidays)
		return {
			"due_at": _end_of_day(nth_working_day_before(start, 3, holidays)),
			"reminder_at": bst_instant(nth_working_day_before(start, 5, holidays), 9),
			"escalate_at": None,  # lapses at the start date instead
		}
	if sla["unit"] == "clock_hour":
		esc = sla.get("escalate_after")
		return {
			"due_at": add_window_hours(opened_at, sla["duration"]),
			"reminder_at": add_window_hours(opened_at, sla["reminder_at"]),
			"escalate_at": None if esc is None else add_window_hours(opened_at, sla["duration"] + esc),
		}
	due_day = nth_working_day_after(bst_date(opened_at), sla["duration"], holidays)
	esc = sla.get("escalate_after")
	return {
		"due_at": _end_of_day(due_day),
		"reminder_at": _end_of_day(due_day),  # reminder when the SLA is reached
		"escalate_at": None if esc is None else _end_of_day(nth_working_day_after(due_day, esc, holidays)),
	}


def working_days_between(start: datetime, end: datetime, holidays: set[str]) -> int:
	d, stop, n = bst_date(start), bst_date(end), 0
	while d < stop:
		d = _add_days(d, 1)
		if is_working_day(d, holidays):
			n += 1
	return n
