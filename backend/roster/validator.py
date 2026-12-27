"""Independent rule checker. It never trusts the solver: generated rosters, manual
edits and data changes all go through the same checks."""
from __future__ import annotations

from collections import defaultdict

from . import rules

SEVERITY_ORDER = {"CRITICAL": 0, "ERROR": 1, "WARNING": 2, "INFO": 3}
BLOCKING = {"CRITICAL", "ERROR"}


def validate(data, month: str, duties, history_duties=None) -> list[dict]:
    days = rules.month_days(month)
    holidays = rules.holiday_dates(data)
    emps = rules.index(data["employees"])
    reqs = rules.index(data["requirements"])
    role = {(a["employee_id"], a["requirement_id"]): a["role"] for a in data["assignments"]}
    label = {rid: rules.req_label(data, rid) for rid in reqs}
    issues: list[dict] = []

    def add(severity, kind, message, date="", emp="", req=""):
        issues.append(dict(severity=severity, type=kind, date=date, employee_id=emp,
                           requirement_id=req, message=message))

    by_req_day = defaultdict(set)
    by_emp_day = defaultdict(list)
    for date, rid, eid, source in duties:
        if rid not in reqs or eid not in emps:
            add("ERROR", "Stale duty", f"{date}: duty refers to a removed employee or requirement",
                date, eid, rid)
            continue
        name = emps[eid]["name"]
        day = next((d for d in days if d.isoformat() == date), None)
        if day is None:
            continue
        valid = True
        leave = rules.leave_on(data, eid, date)
        if leave:
            add("ERROR", "Works during leave",
                f"{name} is rostered on {label[rid]} but has approved {leave['type']}", date, eid, rid)
            valid = False
        if not rules.operates(reqs[rid], day, holidays):
            add("ERROR", "Closed day", f"{label[rid]} does not operate on this day, but {name} is rostered",
                date, eid, rid)
        if (eid, rid) not in role:
            if source == "cover":
                add("INFO", "Temporary cover", f"{name} is covering {label[rid]} (not a regular assignee)",
                    date, eid, rid)
            else:
                add("ERROR", "Not assigned", f"{name} is not assigned to {label[rid]}", date, eid, rid)
                valid = False
        elif role[eid, rid] == "backup":
            add("INFO", "Backup used", f"{name} is backing up {label[rid]}", date, eid, rid)
        pending = rules.leave_on(data, eid, date, "pending")
        if pending:
            add("WARNING", "Pending leave", f"{name} has a pending {pending['type']} request on a rostered day",
                date, eid, rid)
        if valid:
            by_req_day[rid, date].add(eid)
        by_emp_day[eid, date].append(rid)

    for (eid, date), rids in by_emp_day.items():
        emp = emps[eid]
        load = sum(reqs[r]["load"] for r in rids)
        if load > emp["capacity"]:
            add("ERROR", "Over capacity",
                f"{emp['name']} carries {load}% load (limit {emp['capacity']}%): "
                + ", ".join(label[r] for r in rids), date, eid)
        if len({reqs[r]["shift"] for r in rids}) > 1:
            add("ERROR", "Shift clash", f"{emp['name']} has incompatible shifts: "
                + ", ".join(f"{label[r]} ({reqs[r]['shift']})" for r in rids), date, eid)

    worked = {(e, d) for (e, d) in by_emp_day} | {(e, d) for d, _, e, _ in (history_duties or [])}
    hist = rules.history_days(days)
    for eid, emp in emps.items():
        reported = set()
        for kind, window, limit in rules.windows(days, hist, emp["max_days"]):
            on = [d for d in window if (eid, d.isoformat()) in worked]
            if len(on) > limit and (kind, on[-1]) not in reported:
                reported.add((kind, on[-1]))
                what = "in one week" if kind == "week" else "in a 7-day stretch"
                add("ERROR", "No weekly off",
                    f"{emp['name']} works {len(on)} days {what} (limit {limit})", on[-1].isoformat(), eid)
        for d in days:
            if emp["preferred_off"] == rules.DAYS[d.weekday()] and (eid, d.isoformat()) in by_emp_day:
                add("WARNING", "Preference not met",
                    f"{emp['name']} works on preferred off day ({emp['preferred_off']})", d.isoformat(), eid)

    for d in days:
        ds = d.isoformat()
        for rid, req in reqs.items():
            need = rules.required_staff(req, d, holidays)
            have = len(by_req_day.get((rid, ds), ()))
            if have < need:
                why = []
                for (eid, r), rl in role.items():
                    if r != rid or eid in by_req_day.get((rid, ds), ()):
                        continue
                    why.append(f"{emps[eid]['name']} ({rl}): {unavailable_reason(data, eid, rid, ds, by_emp_day, worked, days)}")
                add("CRITICAL", "Coverage gap",
                    f"{label[rid]} needs {need}, has {have}. "
                    + ("; ".join(why) if why else "No one is assigned to this process."), ds, "", rid)

    issues.sort(key=lambda i: (SEVERITY_ORDER[i["severity"]], i["date"], i["message"]))
    return issues


def unavailable_reason(data, eid, rid, ds, by_emp_day, worked, days) -> str:
    emp = rules.index(data["employees"])[eid]
    reqs = rules.index(data["requirements"])
    leave = rules.leave_on(data, eid, ds)
    if leave:
        return "unavailable" if leave["type"] == "unavailable" else f"on {leave['type']}"
    current = [r for r in by_emp_day.get((eid, ds), []) if r != rid]
    if current:
        if sum(reqs[r]["load"] for r in current) + reqs[rid]["load"] > emp["capacity"]:
            return "capacity used by " + ", ".join(rules.req_label(data, r) for r in current)
        if {reqs[r]["shift"] for r in current} - {reqs[rid]["shift"]}:
            return "already on another shift"
    if (eid, ds) not in worked:
        for kind, window, limit in rules.windows(days, rules.history_days(days), emp["max_days"]):
            isos = [d.isoformat() for d in window]
            if ds in isos and sum((eid, i) in worked for i in isos) >= limit:
                return "weekly off (working-day limit reached)"
    return "available but not rostered"


def structural_risks(data) -> list[str]:
    """Set-up problems that will cause gaps in any month."""
    emps = rules.index(data["employees"])
    out = []
    for req in data["requirements"]:
        people = [a["employee_id"] for a in data["assignments"] if a["requirement_id"] == req["id"]]
        label = rules.req_label(data, req["id"])
        special = rules.parse_special(req["special_min"])
        peak = max([req["min_staff"], *special.values()])
        if len(people) < peak:
            out.append(f"{label}: needs up to {peak} people but only {len(people)} assigned.")
            continue
        open_days = {"365": 7, "NO_PH": 7, "NO_SUN_PH": 6}[req["calendar"]]
        if sum(emps[p]["max_days"] for p in people) < req["min_staff"] * open_days:
            out.append(f"{label}: open {open_days} days a week but assignees cannot cover all of them. Add a backup.")
    return out


def employee_status(data, month: str, duties) -> dict[str, dict[str, str]]:
    """Day codes per employee: W work, C temporary cover, WO weekly off, PH holiday,
    LV leave, CO comp-off, NA unavailable, SB available but no client duty."""
    days = rules.month_days(month)
    holidays = rules.holiday_dates(data)
    cells = defaultdict(set)
    for date, _, eid, source in duties:
        cells[eid, date].add(source)
    out = {}
    for emp in data["employees"]:
        eid = emp["id"]
        row, free_by_week = {}, defaultdict(list)
        for d in days:
            ds = d.isoformat()
            leave = rules.leave_on(data, eid, ds)
            if (eid, ds) in cells:
                row[ds] = "C" if "cover" in cells[eid, ds] else "W"
            elif leave:
                row[ds] = {"comp-off": "CO", "unavailable": "NA"}.get(leave["type"], "LV")
            elif ds in holidays:
                row[ds] = "PH"
            else:
                row[ds] = "SB"
                free_by_week[rules.week_key(d)].append(d)
        for free in free_by_week.values():
            free.sort(key=lambda d: (rules.DAYS[d.weekday()] != emp["preferred_off"], d.weekday() != 6, d))
            for d in free[: 7 - emp["max_days"]]:
                row[d.isoformat()] = "WO"
        out[eid] = row
    return out
