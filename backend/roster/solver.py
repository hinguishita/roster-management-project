"""Monthly roster generation with Google OR-Tools CP-SAT.

A duty is [date, requirement_id, employee_id, source].

Hard constraints (never broken by the solver): approved leave, operating calendar,
assignment eligibility, daily capacity, one shift per day, weekly working-day cap,
max 6 consecutive days.

Coverage is modelled with a heavily penalised "shortage" variable instead of a hard
constraint, so an impossible month still produces a roster and every gap is visible.
"""
from __future__ import annotations

import datetime as dt

from ortools.sat.python import cp_model

from . import rules

W_SHORTAGE = 100_000   # mandatory coverage: dominates everything else
W_BACKUP = 200         # prefer the primary owner over a backup
W_STABILITY = 60       # when repairing, avoid moving people around
W_PREF_OFF = 120       # preference: preferred weekly-off day
W_PRIMARY = 20         # reward owners for handling their own work
W_SUNDAY_FAIR = 15     # preference: spread Sunday work


def generate(data, month: str, previous=None, from_date: str | None = None,
             locks=None, history_duties=None, time_limit: float = 15.0) -> dict:
    """Build a roster.

    previous   : existing duties; with it the solver changes as little as possible.
    from_date  : duties before this date are frozen (already worked).
    locks      : [[employee_id, date], ...] manual decisions to preserve.
    """
    days = rules.month_days(month)
    hist = rules.history_days(days)
    holidays = rules.holiday_dates(data)
    reqs = rules.index(data["requirements"])
    emps = rules.index(data["employees"])
    role = {(a["employee_id"], a["requirement_id"]): a["role"] for a in data["assignments"]}
    previous = previous or []
    locks = {tuple(x) for x in (locks or [])}

    # Duties that must be kept exactly: frozen past and manual locks (leave still wins).
    fixed: set[tuple] = set()
    fixed_source = {}
    for date, rid, eid, source in previous:
        if rid not in reqs or eid not in emps:
            continue
        frozen = from_date is not None and date < from_date
        if frozen or ((eid, date) in locks and not rules.leave_on(data, eid, date)):
            fixed.add((eid, rid, date))
            fixed_source[(eid, rid, date)] = source

    m = cp_model.CpModel()
    x: dict[tuple, cp_model.IntVar] = {}
    for d in days:
        ds = d.isoformat()
        past = from_date is not None and ds < from_date
        for (eid, rid) in role:
            if past or (eid, ds) in locks:
                continue
            if rules.required_staff(reqs[rid], d, holidays) == 0 or rules.leave_on(data, eid, ds):
                continue
            x[eid, rid, ds] = m.new_bool_var(f"x_{eid}_{rid}_{ds}")
    for key in fixed:
        x[key] = m.new_constant(1)

    by_emp_day: dict[tuple, list] = {}
    by_req_day: dict[tuple, list] = {}
    for (eid, rid, ds) in x:
        by_emp_day.setdefault((eid, ds), []).append(rid)
        by_req_day.setdefault((rid, ds), []).append(eid)

    hist_worked = {(eid, date) for date, _, eid, _ in (history_duties or [])}
    work: dict[tuple, object] = {}
    for (eid, ds), rids in by_emp_day.items():
        w = m.new_bool_var(f"w_{eid}_{ds}")
        work[eid, ds] = w
        for rid in rids:
            m.add_implication(x[eid, rid, ds], w)
        m.add_bool_or([x[eid, rid, ds] for rid in rids]).only_enforce_if(w)

        # Capacity and shifts. Forced duties may already exceed them: allow exactly
        # that much (the validator reports it) so the model can never be infeasible.
        forced = [r for r in rids if (eid, r, ds) in fixed]
        cap = max(emps[eid]["capacity"], sum(reqs[r]["load"] for r in forced))
        m.add(sum(reqs[r]["load"] * x[eid, r, ds] for r in rids) <= cap)
        shifts = sorted({reqs[r]["shift"] for r in rids})
        if len(shifts) > 1:
            used = {s: m.new_bool_var(f"s_{eid}_{ds}_{s}") for s in shifts}
            for r in rids:
                m.add_implication(x[eid, r, ds], used[reqs[r]["shift"]])
            m.add(sum(used.values()) <= max(1, len({reqs[r]["shift"] for r in forced})))

    # Weekly cap and consecutive-day limit, including the previous month's tail.
    for eid, emp in emps.items():
        for _, window, limit in rules.windows(days, hist, emp["max_days"]):
            terms, forced_n = [], 0
            for d in window:
                ds = d.isoformat()
                if d < days[0]:
                    n = 1 if (eid, ds) in hist_worked else 0
                    terms.append(n)
                    forced_n += n
                elif (eid, ds) in work:
                    terms.append(work[eid, ds])
                    forced_n += any((eid, r, ds) in fixed for r in by_emp_day[eid, ds])
            if len(terms) > limit:
                m.add(sum(terms) <= max(limit, forced_n))

    objective = []
    shortages = []
    for d in days:
        ds = d.isoformat()
        for rid, req in reqs.items():
            need = rules.required_staff(req, d, holidays)
            if need == 0 or (from_date and ds < from_date):
                continue
            short = m.new_int_var(0, need, f"short_{rid}_{ds}")
            m.add(sum(x[e, rid, ds] for e in by_req_day.get((rid, ds), [])) + short >= need)
            shortages.append(short)
            objective.append(W_SHORTAGE * short)

    prev_set = {(eid, rid, date) for date, rid, eid, _ in previous}
    for key, var in x.items():
        if key in fixed:
            continue
        eid, rid, ds = key
        objective.append((W_BACKUP if role.get((eid, rid)) == "backup" else -W_PRIMARY) * var)
        if previous:
            objective.append((-W_STABILITY if key in prev_set else W_STABILITY) * var)

    sunday_totals = []
    for eid, emp in emps.items():
        sundays = []
        for d in days:
            w = work.get((eid, d.isoformat()))
            if w is None:
                continue
            if emp["preferred_off"] == rules.DAYS[d.weekday()]:
                objective.append(W_PREF_OFF * w)
            if d.weekday() == 6:
                sundays.append(w)
        if sundays:
            sunday_totals.append(sum(sundays))
    if sunday_totals:
        most = m.new_int_var(0, 6, "max_sundays")
        for total in sunday_totals:
            m.add(most >= total)
        objective.append(W_SUNDAY_FAIR * most)

    m.minimize(sum(objective))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 8
    solver.parameters.random_seed = 7
    solver.parameters.relative_gap_limit = 0.001
    status = solver.solve(m)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(f"Solver could not build a roster ({solver.status_name(status)}). "
                           "Try again with a longer time limit.")

    duties = sorted(
        [ds, rid, eid, fixed_source.get((eid, rid, ds), "auto")]
        for (eid, rid, ds), var in x.items() if solver.value(var)
    )
    return {
        "duties": duties,
        "status": solver.status_name(status),
        "shortage": int(sum(solver.value(s) for s in shortages)),
        "seconds": round(solver.wall_time, 2),
    }


def diff(old, new):
    a = {(d, r, e) for d, r, e, _ in old}
    b = {(d, r, e) for d, r, e, _ in new}
    rows = [("removed", *k) for k in a - b] + [("added", *k) for k in b - a]
    return sorted(rows, key=lambda t: (t[1], t[2], t[0]))


def previous_month(month: str) -> str:
    first = dt.date.fromisoformat(month + "-01")
    return (first - dt.timedelta(days=1)).strftime("%Y-%m")
