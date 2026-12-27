"""Calendar and availability rules shared by the solver and the validator."""
from __future__ import annotations

import calendar
import datetime as dt

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
CALENDARS = {
    "365": "All days (incl. Sundays and public holidays)",
    "NO_PH": "Daily, public holidays off",
    "NO_SUN_PH": "Sundays and public holidays off",
}
SHIFTS = ["General", "Morning", "Evening"]
MAX_CONSECUTIVE = 6


def month_days(month: str) -> list[dt.date]:
    y, m = map(int, month.split("-"))
    return [dt.date(y, m, d) for d in range(1, calendar.monthrange(y, m)[1] + 1)]


def holiday_dates(data) -> set[str]:
    return {h["date"] for h in data["holidays"]}


def operates(req, day: dt.date, holidays: set[str]) -> bool:
    """Brand/process operating calendar. Independent of any employee's schedule."""
    cal = req["calendar"]
    if cal == "365":
        return True
    if day.isoformat() in holidays:
        return False
    return not (cal == "NO_SUN_PH" and day.weekday() == 6)


def parse_special(text) -> dict[int, int]:
    """'Mon=2, Sat=2' -> {0: 2, 5: 2}. Raises ValueError on bad input."""
    out: dict[int, int] = {}
    for part in str(text or "").split(","):
        if not part.strip():
            continue
        name, _, num = part.partition("=")
        name = name.strip().title()[:3]
        if name not in DAYS or not num.strip().isdigit():
            raise ValueError(f"Bad day override '{part.strip()}'. Use e.g. Mon=2, Sat=1")
        out[DAYS.index(name)] = int(num)
    return out


def required_staff(req, day: dt.date, holidays: set[str]) -> int:
    if not operates(req, day, holidays):
        return 0
    return parse_special(req["special_min"]).get(day.weekday(), int(req["min_staff"]))


def leave_on(data, emp_id: str, day: str, status: str = "approved"):
    for lv in data["leaves"]:
        if lv["employee_id"] == emp_id and lv["status"] == status and lv["start"] <= day <= lv["end"]:
            return lv
    return None


def index(rows) -> dict:
    return {r["id"]: r for r in rows}


def req_label(data, req_id: str) -> str:
    req = index(data["requirements"]).get(req_id)
    if not req:
        return f"deleted requirement {req_id}"
    brand = index(data["brands"])[req["brand_id"]]["name"]
    proc = index(data["processes"])[req["process_id"]]["name"]
    return f"{brand} / {proc}"


def week_key(day: dt.date):
    return day.isocalendar()[:2]


def windows(days: list[dt.date], history: list[dt.date], max_days_week: int):
    """Yield (kind, dates_in_window, limit) for weekly-cap and consecutive-day rules.

    `history` holds the last days of the previous month, so limits carry across months.
    """
    all_days = history + days
    weeks: dict = {}
    for d in all_days:
        weeks.setdefault(week_key(d), []).append(d)
    current = set(days)
    for ds in weeks.values():
        if current & set(ds):
            yield "week", ds, max_days_week
    for i in range(len(all_days) - MAX_CONSECUTIVE):
        ds = all_days[i : i + MAX_CONSECUTIVE + 1]
        if current & set(ds):
            yield "consecutive", ds, MAX_CONSECUTIVE


def history_days(days: list[dt.date]) -> list[dt.date]:
    return [days[0] - dt.timedelta(days=i) for i in range(MAX_CONSECUTIVE, 0, -1)]
