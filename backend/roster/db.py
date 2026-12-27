"""SQLite storage. Foreign keys are enforced; every save is validated first."""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import tempfile
from contextlib import closing

from . import rules, seed


def _default_db_path():
    configured = os.environ.get("ROSTER_DB")
    if configured:
        return configured
    if os.environ.get("VERCEL"):
        return os.path.join(tempfile.gettempdir(), "smart-roster.db")
    return "roster.db"


DB_PATH = _default_db_path()

# table: (columns, extra SQL). Order matters: parents before children.
TABLES = {
    "pods": (["id", "name", "lead_id"], ""),
    "employees": (["id", "name", "pod_id", "max_days", "preferred_off", "capacity"],
                  ", FOREIGN KEY(pod_id) REFERENCES pods(id)"),
    "brands": (["id", "name"], ""),
    "processes": (["id", "name"], ""),
    "requirements": (["id", "brand_id", "process_id", "calendar", "shift", "min_staff", "special_min", "load"],
                     ", FOREIGN KEY(brand_id) REFERENCES brands(id), FOREIGN KEY(process_id) REFERENCES processes(id)"),
    "assignments": (["id", "requirement_id", "employee_id", "role"],
                    ", FOREIGN KEY(requirement_id) REFERENCES requirements(id),"
                    " FOREIGN KEY(employee_id) REFERENCES employees(id)"),
    "leaves": (["id", "employee_id", "start", "end", "type", "status", "note"],
               ", FOREIGN KEY(employee_id) REFERENCES employees(id)"),
    "holidays": (["date", "name"], ""),
}
INT_COLS = {"max_days", "capacity", "min_staff", "load"}
OPTIONAL = {"preferred_off", "special_min", "note", "lead_id"}
CHOICES = {
    "calendar": list(rules.CALENDARS), "shift": rules.SHIFTS, "role": ["primary", "backup"],
    "type": ["leave", "comp-off", "unavailable"], "status": ["approved", "pending", "rejected"],
    "preferred_off": rules.DAYS + [""],
}


def connect():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init(force_seed: bool = False):
    with closing(connect()) as con, con:
        for t, (cols, extra) in TABLES.items():
            key = cols[0]
            defs = ", ".join(f'"{c}" {"INTEGER" if c in INT_COLS else "TEXT"}'
                             + (" PRIMARY KEY" if c == key else "") for c in cols)
            con.execute(f"CREATE TABLE IF NOT EXISTS {t} ({defs}{extra})")
        con.execute("CREATE TABLE IF NOT EXISTS rosters (month TEXT PRIMARY KEY, body TEXT)")
        con.execute("CREATE TABLE IF NOT EXISTS audit (ts TEXT, month TEXT, message TEXT)")
        empty = con.execute("SELECT COUNT(*) FROM employees").fetchone()[0] == 0
    if force_seed or empty:
        data = seed.build()
        with closing(connect()) as con, con:
            con.execute("DELETE FROM rosters")
            con.execute("DELETE FROM audit")
        save(data)


def load() -> dict:
    with closing(connect()) as con:
        return {t: [dict(r) for r in con.execute(f"SELECT * FROM {t} ORDER BY 1")] for t in TABLES}


def check(data) -> list[str]:
    """Human-readable integrity errors; empty list means safe to save."""
    errors = []
    for t, (cols, _) in TABLES.items():
        seen = set()
        for row in data[t]:
            for c in cols:
                v = row.get(c)
                if c not in OPTIONAL and (v is None or str(v).strip() == ""):
                    errors.append(f"{t}: '{c}' is required (row {row.get(cols[0]) or '?'})")
                elif c in CHOICES and (v or "") not in CHOICES[c]:
                    errors.append(f"{t} {row.get(cols[0])}: '{v}' is not a valid {c}")
                elif c in INT_COLS and v is not None and int(v) < 0:
                    errors.append(f"{t} {row.get(cols[0])}: {c} cannot be negative")
            if row.get(cols[0]) in seen:
                errors.append(f"{t}: duplicate {cols[0]} '{row.get(cols[0])}'")
            seen.add(row.get(cols[0]))
    if errors:
        return errors
    ids = {t: {r[TABLES[t][0][0]] for r in data[t]} for t in TABLES}
    refs = [("employees", "pod_id", "pods"), ("requirements", "brand_id", "brands"),
            ("requirements", "process_id", "processes"), ("assignments", "requirement_id", "requirements"),
            ("assignments", "employee_id", "employees"), ("leaves", "employee_id", "employees"),
            ("pods", "lead_id", "employees")]
    for t, col, parent in refs:
        for row in data[t]:
            if row[col] and row[col] not in ids[parent]:
                errors.append(f"{t} {row['id']}: {col} '{row[col]}' does not exist in {parent}. "
                              "Remove or reassign the dependent rows first.")
    pairs = [(a["requirement_id"], a["employee_id"]) for a in data["assignments"]]
    if len(pairs) != len(set(pairs)):
        errors.append("assignments: the same employee is assigned twice to one requirement")
    for e in data["employees"]:
        if not 1 <= int(e["max_days"]) <= 6:
            errors.append(f"{e['name']}: max days per week must be 1 to 6")
    for r in data["requirements"]:
        try:
            rules.parse_special(r["special_min"])
        except ValueError as exc:
            errors.append(f"{r['id']}: {exc}")
    for row, col in [(x, c) for x in data["leaves"] for c in ("start", "end")] + \
                    [(x, "date") for x in data["holidays"]]:
        try:
            dt.date.fromisoformat(row[col])
        except ValueError:
            errors.append(f"Bad date '{row[col]}' (use YYYY-MM-DD)")
    for lv in data["leaves"]:
        if lv["end"] < lv["start"]:
            errors.append(f"Leave {lv['id']}: end date is before start date")
    return errors


def save(data):
    errors = check(data)
    if errors:
        raise ValueError("\n".join(errors[:12]))
    with closing(connect()) as con, con:
        con.execute("PRAGMA defer_foreign_keys = ON")
        for t in reversed(list(TABLES)):
            con.execute(f"DELETE FROM {t}")
        for t, (cols, _) in TABLES.items():
            names = ", ".join(f'"{c}"' for c in cols)
            marks = ", ".join("?" * len(cols))
            con.executemany(f"INSERT INTO {t} ({names}) VALUES ({marks})",
                            [[row.get(c) if row.get(c) is not None else "" for c in cols] for row in data[t]])


def get_roster(month: str) -> dict | None:
    with closing(connect()) as con:
        row = con.execute("SELECT body FROM rosters WHERE month=?", (month,)).fetchone()
    return json.loads(row["body"]) if row else None


def put_roster(month: str, roster: dict, message: str):
    with closing(connect()) as con, con:
        con.execute("INSERT OR REPLACE INTO rosters VALUES (?, ?)", (month, json.dumps(roster)))
        con.execute("INSERT INTO audit VALUES (?, ?, ?)",
                    (dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), month, message))


def audit(month: str) -> list[dict]:
    with closing(connect()) as con:
        return [dict(r) for r in con.execute(
            "SELECT ts, message FROM audit WHERE month=? ORDER BY rowid DESC LIMIT 50", (month,))]


def next_id(rows, prefix: str, width: int = 3) -> str:
    nums = [int(r["id"][len(prefix):]) for r in rows
            if r["id"].startswith(prefix) and r["id"][len(prefix):].isdigit()]
    return f"{prefix}{max(nums, default=0) + 1:0{width}d}"
