"""Server-rendered HTML interface for the roster application."""
from __future__ import annotations

import csv
import datetime as dt
import hmac
import io
import os
import secrets
from collections import Counter

from flask import Flask, abort, flash, redirect, render_template, request, send_file, session, url_for
from openpyxl import Workbook

from . import db, resolver, rules, solver, validator

app = Flask(__name__, template_folder="../../frontend/templates",
            static_folder="../../frontend/static")
app.secret_key = os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

PAGES = ("Overview", "Roster views", "Conflicts and fixes", "Edit a day", "Handle a change", "Setup data")
VIEWS = ("Company", "Pod", "Brand", "Process", "Employee", "Day")
STATUS_LABELS = {
    "W": "Working", "C": "Cover", "WO": "Weekly off", "PH": "Holiday",
    "LV": "Leave", "CO": "Comp-off", "NA": "Unavailable", "SB": "Standby",
}
STATUS_COLORS = {
    "W": "#c7f0d8", "C": "#bfdbfe", "WO": "#e5e7eb", "PH": "#fde68a",
    "LV": "#fecaca", "CO": "#e9d5ff", "NA": "#fca5a5", "SB": "#ffffff",
}
REPAIR_PREVIEWS: dict[str, tuple[str, list, dict]] = {}


def _name(employees, employee_id):
    return employees.get(employee_id, {}).get("name", employee_id)


def _requirement_label(data, requirement_id):
    return rules.req_label(data, requirement_id)


app.jinja_env.filters["requirement_name"] = _requirement_label
app.jinja_env.globals["rules_calendars"] = rules.CALENDARS
app.jinja_env.globals["db_int_cols"] = db.INT_COLS


def _day_label(date_string):
    return dt.date.fromisoformat(date_string).strftime("%a %d %b")


def _history(month):
    previous = db.get_roster(solver.previous_month(month))
    return (previous or {}).get("duties", [])


def _grid_rows(data, employee_ids, status, dates, duties, employees, pods):
    rows = []
    for employee_id in employee_ids:
        employee = employees[employee_id]
        row = {
            "Employee": _name(employees, employee_id),
            "Pod": pods[employee["pod_id"]]["name"],
        }
        for day in dates:
            row[day.strftime("%d %a")] = status[employee_id][day.isoformat()]
        rows.append(row)
    return rows


def _coverage_rows(data, requirement_ids, dates, duties, requirements):
    holidays = rules.holiday_dates(data)
    counts = Counter(
        (requirement_id, date)
        for date, requirement_id, employee_id, _ in duties
        if not rules.leave_on(data, employee_id, date)
    )
    rows = []
    for requirement_id in requirement_ids:
        row = {"Brand / process": _requirement_label(data, requirement_id)}
        for day in dates:
            date = day.isoformat()
            needed = rules.required_staff(requirements[requirement_id], day, holidays)
            present = counts[requirement_id, date]
            row[day.strftime("%d %a")] = (
                "Closed" if needed == 0 else f"{present}/{needed} {'✓' if present >= needed else '!'}"
            )
        rows.append(row)
    return rows


def _route(month, page):
    return redirect(url_for("home", month=month, page=page))


def _store(month, roster, duties, locks, message):
    was_published = roster and roster["status"] == "published"
    db.put_roster(
        month,
        {"duties": sorted(duties), "locks": locks, "status": "draft"},
        message + (" (published roster changed, needs re-publishing)" if was_published else ""),
    )


def _save_table(data, table_name):
    if table_name not in db.TABLES:
        abort(404)
    columns = db.TABLES[table_name][0]
    removed = {int(value) for value in request.form.getlist("delete")}
    rows = []
    existing = data[table_name]
    prefix = {
        "employees": ("E", 2), "pods": ("P", 1), "brands": ("B", 2),
        "processes": ("N", 2), "requirements": ("R", 3),
        "assignments": ("A", 3), "leaves": ("L", 3),
    }.get(table_name)
    for index in range(len(existing) + 1):
        if index in removed:
            continue
        row = {}
        for column in columns:
            value = request.form.get(f"row_{index}_{column}", "").strip()
            if column in db.INT_COLS:
                row[column] = int(value) if value else None
            else:
                row[column] = value
        if index >= len(existing) and not any(str(value or "").strip() for value in row.values()):
            continue
        if prefix and not row.get("id"):
            row["id"] = db.next_id([item for item in rows + existing if item.get("id")], *prefix)
        rows.append(row)
    db.save(dict(data, **{table_name: rows}))


def _handle_post(month, page, data, roster, duties, issues, history, employees, requirements):
    action = request.form.get("action", "")
    if action == "generate":
        result = solver.generate(data, month, history_duties=history)
        _store(month, roster, result["duties"], [], "Generated roster")
        flash(f"Roster generated in {result['seconds']}s. Unfilled slots: {result['shortage']}.", "success")
    elif action == "repair":
        if not roster:
            flash("Generate a roster before repairing it.", "error")
        else:
            result = solver.generate(data, month, previous=duties, locks=roster["locks"])
            changed = len(solver.diff(duties, result["duties"]))
            _store(month, roster, result["duties"], roster["locks"], f"Repaired roster ({changed} changes)")
            flash(f"Repair done: {changed} duty changes. Unfilled slots: {result['shortage']}.", "success")
    elif action == "publish":
        approver = request.form.get("approver", "").strip()
        reason = request.form.get("reason", "").strip()
        blocking = [issue for issue in issues if issue["severity"] in validator.BLOCKING]
        if not roster or not approver or (blocking and not reason):
            flash("Enter an approver and, when there are blocking issues, an override reason.", "error")
        else:
            note = f"Published by {approver}"
            if blocking:
                note += f" with {len(blocking)} open issue(s): {reason}"
            db.put_roster(month, dict(roster, status="published"), note)
            flash(note, "success")
    elif action == "apply-cover":
        gap_index = int(request.form.get("gap", "-1"))
        gaps = [issue for issue in issues if issue["type"] == "Coverage gap"]
        if not roster or not 0 <= gap_index < len(gaps):
            flash("That coverage gap is no longer available.", "error")
        else:
            gap = gaps[gap_index]
            options = resolver.recommend(
                data, month, duties, gap["date"], gap["requirement_id"], history
            )
            option_index = int(request.form.get("option", "-1"))
            if not 0 <= option_index < len(options):
                flash("Choose a valid cover recommendation.", "error")
            else:
                chosen = options[option_index]
                if not chosen["clean"] and request.form.get("accept_exception") != "yes":
                    flash("Confirm the rule exception before applying this cover.", "error")
                else:
                    locks = roster["locks"] + [[chosen["employee_id"], gap["date"]]]
                    _store(
                        month, roster,
                        duties + [[gap["date"], gap["requirement_id"], chosen["employee_id"], "cover"]],
                        locks,
                        f"{chosen['name']} covers {_requirement_label(data, gap['requirement_id'])} on {gap['date']}",
                    )
                    flash("Cover applied and checked again.", "success")
    elif action == "save-edit":
        employee_id = request.form.get("employee_id", "")
        date = request.form.get("date", "")
        if not roster or employee_id not in employees or date not in {
            day.isoformat() for day in rules.month_days(month)
        }:
            flash("Choose a valid employee and date.", "error")
        else:
            picked = request.form.getlist("requirements")
            if any(requirement_id not in requirements for requirement_id in picked):
                flash("Choose valid requirements for this person.", "error")
            else:
                current = [duty for duty in duties if duty[0] == date and duty[2] == employee_id]
                others = [duty for duty in duties if not (duty[0] == date and duty[2] == employee_id)]
                old_source = {duty[1]: duty[3] for duty in current}
                assigned = {a["requirement_id"] for a in data["assignments"] if a["employee_id"] == employee_id}
                proposed = others + [
                    [date, rid, employee_id, old_source.get(rid, "manual" if rid in assigned else "cover")]
                    for rid in picked
                ]
                locks = [lock for lock in roster["locks"] if lock != [employee_id, date]] + [[employee_id, date]]
                _store(month, roster, proposed, locks, f"Manual edit: {_name(employees, employee_id)} on {date}")
                flash("Saved and locked. Repair will keep this decision.", "success")
    elif action == "unlock":
        employee_id, date = request.form.get("employee_id", ""), request.form.get("date", "")
        if not roster or [employee_id, date] not in roster["locks"]:
            flash("That day is not locked.", "error")
        else:
            locks = [lock for lock in roster["locks"] if lock != [employee_id, date]]
            _store(month, roster, duties, locks, f"Unlocked {_name(employees, employee_id)} on {date}")
            flash("Unlocked.", "success")
    elif action == "record-leave":
        employee_id = request.form.get("employee_id", "")
        start, end = request.form.get("start", ""), request.form.get("end", "")
        if employee_id not in employees:
            flash("Choose a valid employee.", "error")
        else:
            leave = {
                "id": db.next_id(data["leaves"], "L"), "employee_id": employee_id,
                "start": start, "end": end, "type": request.form.get("type", ""),
                "status": "approved", "note": request.form.get("note", "").strip(),
            }
            try:
                db.save(dict(data, leaves=data["leaves"] + [leave]))
            except (ValueError, TypeError) as exc:
                flash(str(exc), "error")
            else:
                flash(f"Recorded {leave['type']} for {_name(employees, employee_id)}.", "success")
    elif action == "save-requirement":
        rid = request.form.get("requirement_id", "")
        req = next((item for item in data["requirements"] if item["id"] == rid), None)
        if not req:
            flash("Choose a valid brand/process requirement.", "error")
        else:
            calendar = request.form.get("calendar", "")
            staff = request.form.get("min_staff", "").strip()
            special = request.form.get("special_min", "").strip()
            if calendar:
                req["calendar"] = calendar
            if staff:
                try:
                    req["min_staff"] = int(staff)
                except ValueError:
                    flash("Minimum staff must be a whole number.", "error")
                    return
            if special:
                req["special_min"] = special
            try:
                db.save(data)
            except ValueError as exc:
                flash(str(exc), "error")
            else:
                flash("Requirement updated.", "success")
    elif action == "preview-repair":
        from_date = request.form.get("from_date", "")
        if not roster or from_date not in {day.isoformat() for day in rules.month_days(month)}:
            flash("Choose a valid repair date.", "error")
        else:
            result = solver.generate(
                data, month, previous=duties, locks=roster["locks"], from_date=from_date
            )
            token = secrets.token_urlsafe(24)
            REPAIR_PREVIEWS[token] = (month, duties, result)
            session["repair_preview"] = token
            flash("Repair preview is ready.", "success")
    elif action == "apply-repair":
        token = session.get("repair_preview")
        preview = REPAIR_PREVIEWS.get(token)
        if not roster or not preview or preview[0] != month or preview[1] != duties:
            flash("The repair preview is stale. Create a new preview.", "error")
        else:
            result = preview[2]
            changed = len(solver.diff(duties, result["duties"]))
            del REPAIR_PREVIEWS[token]
            session.pop("repair_preview", None)
            _store(month, roster, result["duties"], roster["locks"], f"Applied repair ({changed} changes)")
            flash("Repair applied. Remaining gaps are on 'Conflicts and fixes'.", "success")
    elif action == "save-table":
        table_name = request.form.get("table", "")
        try:
            _save_table(data, table_name)
        except (ValueError, TypeError) as exc:
            flash(str(exc), "error")
        else:
            flash(f"Saved {table_name}.", "success")
    elif action == "reset":
        if request.form.get("confirm") != "yes":
            flash("Confirm the reset before restoring sample data.", "error")
        else:
            db.init(force_seed=True)
            session.pop("repair_preview", None)
            flash("Sample data restored.", "success")
    else:
        flash("Unknown action.", "error")


@app.route("/", methods=["GET", "POST"])
def home():
    db.init()
    months = [f"2027-{number:02d}" for number in range(1, 13)]
    month = request.values.get("month", "2027-01")
    if month not in months:
        abort(400)
    page = request.values.get("page", "Overview")
    if page not in PAGES:
        abort(404)
    secret = os.environ.get("APP_PASSWORD")
    if secret and not session.get("authed"):
        return redirect(url_for("login", next=request.full_path))

    data = db.load()
    employees = rules.index(data["employees"])
    requirements = rules.index(data["requirements"])
    brands = rules.index(data["brands"])
    processes = rules.index(data["processes"])
    pods = rules.index(data["pods"])
    roster = db.get_roster(month)
    duties = roster["duties"] if roster else []
    history = _history(month)
    dates = rules.month_days(month)
    issues = validator.validate(data, month, duties, history) if roster else []

    if request.method == "POST":
        try:
            _handle_post(month, page, data, roster, duties, issues, history, employees, requirements)
        except (ValueError, TypeError, RuntimeError) as exc:
            flash(str(exc), "error")
        return _route(month, page)

    month_name = dt.date.fromisoformat(month + "-01").strftime("%B %Y")
    context = {
        "month": month, "month_name": month_name, "months": months, "page": page, "pages": PAGES,
        "data": data, "employees": employees, "requirements": requirements, "brands": brands,
        "processes": processes, "pods": pods, "roster": roster, "duties": duties,
        "history": history, "dates": dates, "issues": issues, "day_label": _day_label,
        "status_labels": STATUS_LABELS, "status_colors": STATUS_COLORS,
    }

    if page == "Overview":
        blocking = [issue for issue in issues if issue["severity"] in validator.BLOCKING]
        gaps = [issue for issue in issues if issue["type"] == "Coverage gap"]
        holidays = rules.holiday_dates(data)
        slots = sum(rules.required_staff(req, day, holidays) > 0
                    for req in requirements.values() for day in dates)
        context.update({
            "blocking": blocking, "gaps": gaps, "severity_counts": Counter(i["severity"] for i in issues),
            "coverage_percent": 100 * (slots - len(gaps)) / max(slots, 1),
            "working_counts": Counter(
                date for date, _ in {(date, employee_id) for date, _, employee_id, _ in duties}
            ),
            "risks": validator.structural_risks(data),
            "audit": db.audit(month) if roster else [],
        })
    elif page == "Roster views":
        view = request.args.get("view", "Company")
        if view not in VIEWS:
            view = "Company"
        selected = request.args.get("selected", "")
        if not selected:
            choices = {
                "Pod": pods, "Brand": brands, "Process": processes, "Employee": employees,
            }.get(view, {})
            selected = next(iter(choices), "")
        status = validator.employee_status(data, month, duties) if roster else {}
        context.update({"view": view, "selected": selected, "status": status, "view_options": VIEWS})
        if roster:
            employee_ids = list(employees)
            requirement_ids = list(requirements)
            if view == "Pod" and selected in pods:
                employee_ids = [eid for eid in employees if employees[eid]["pod_id"] == selected]
                context["pod_lead"] = _name(employees, pods[selected]["lead_id"])
            elif view == "Brand" and selected in brands:
                requirement_ids = [rid for rid, req in requirements.items() if req["brand_id"] == selected]
            elif view == "Process" and selected in processes:
                requirement_ids = [rid for rid, req in requirements.items() if req["process_id"] == selected]
            elif view == "Employee" and selected in employees:
                employee_ids = [selected]
            context["grid_rows"] = _grid_rows(data, employee_ids, status, dates, duties, employees, pods)
            context["table_headers"] = list(context["grid_rows"][0]) if context["grid_rows"] else ["Employee", "Pod"]
            if view in ("Brand", "Process") and selected:
                context["coverage_rows"] = _coverage_rows(data, requirement_ids, dates, duties, requirements)
                context["assignments"] = [
                    {"requirement": _requirement_label(data, assignment["requirement_id"]),
                     "employee": _name(employees, assignment["employee_id"]), "role": assignment["role"]}
                    for assignment in data["assignments"] if assignment["requirement_id"] in requirement_ids
                ]
            if view == "Employee" and selected in employees:
                holidays = rules.holiday_dates(data)
                context["employee_status_rows"] = [
                    {"date": _day_label(day.isoformat()), "status": status[selected][day.isoformat()],
                     "work": ", ".join(_requirement_label(data, rid) for date, rid, eid, _ in duties
                                       if date == day.isoformat() and eid == selected)}
                    for day in dates
                ]
                context["employee_comp_earned"] = sum(
                    status[selected][holiday] in ("W", "C")
                    for holiday in holidays if holiday in status[selected]
                )
            if view == "Day":
                date = request.args.get("date", dates[0].isoformat())
                if date not in {day.isoformat() for day in dates}:
                    date = dates[0].isoformat()
                context["selected_date"] = date
                context["day_rows"] = [
                    {"employee": _name(employees, eid), "pod": pods[employees[eid]["pod_id"]]["name"],
                     "status": status[eid][date],
                     "work": ", ".join(_requirement_label(data, rid) for d, rid, worker, _ in duties
                                       if d == date and worker == eid)}
                    for eid in employees
                ]
                context["day_gaps"] = [issue for issue in issues
                                       if issue["type"] == "Coverage gap" and issue["date"] == date]
    elif page == "Conflicts and fixes":
        gaps = [issue for issue in issues if issue["type"] == "Coverage gap"]
        gap_index = request.args.get("gap", "0")
        try:
            gap_index = int(gap_index)
        except ValueError:
            gap_index = 0
        if gaps and 0 <= gap_index < len(gaps):
            gap = gaps[gap_index]
            context["selected_gap_index"] = gap_index
            context["selected_gap"] = gap
            context["cover_options"] = resolver.recommend(
                data, month, duties, gap["date"], gap["requirement_id"], history
            )
        context["gaps"] = gaps
        selected_severities = request.args.getlist("severity")
        if not selected_severities:
            selected_severities = ["CRITICAL", "ERROR", "WARNING"]
        context["shown_issues"] = [
            issue for issue in issues if issue["severity"] in selected_severities
        ]
    elif page == "Edit a day":
        employee_id = request.args.get("employee_id", next(iter(employees), ""))
        date = request.args.get("date", dates[0].isoformat())
        if employee_id not in employees:
            employee_id = next(iter(employees), "")
        if date not in {day.isoformat() for day in dates}:
            date = dates[0].isoformat()
        current = [duty for duty in duties if duty[0] == date and duty[2] == employee_id]
        assigned = [a["requirement_id"] for a in data["assignments"] if a["employee_id"] == employee_id]
        options = list(dict.fromkeys(assigned + [d[1] for d in current] + list(requirements)))
        selected_requirements = request.args.getlist("requirements") or [d[1] for d in current]
        others = [duty for duty in duties if not (duty[0] == date and duty[2] == employee_id)]
        old_source = {duty[1]: duty[3] for duty in current}
        proposed = others + [
            [date, rid, employee_id, old_source.get(rid, "manual" if rid in assigned else "cover")]
            for rid in selected_requirements if rid in requirements
        ]
        after = validator.validate(data, month, proposed, history) if roster else []
        issue_key = lambda issue: (issue["severity"], issue["type"], issue["date"], issue["message"])
        current_keys = {issue_key(issue) for issue in issues}
        after_keys = {issue_key(issue) for issue in after}
        context.update({
            "selected_employee": employee_id, "selected_date": date, "edit_options": options,
            "selected_requirements": selected_requirements,
            "new_issues": [i for i in after if issue_key(i) not in current_keys and i["severity"] != "INFO"],
            "fixed_issues": [i for i in issues if issue_key(i) not in after_keys and i["severity"] != "INFO"],
            "is_locked": roster is not None and [employee_id, date] in roster["locks"],
        })
    elif page == "Handle a change":
        context["blocking"] = [issue for issue in issues if issue["severity"] in validator.BLOCKING]
        token = session.get("repair_preview")
        preview = REPAIR_PREVIEWS.get(token)
        if preview and roster and preview[0] == month and preview[1] == duties:
            result = preview[2]
            context["preview_changes"] = [
                {"change": change, "date": date, "requirement": _requirement_label(data, rid),
                 "employee": _name(employees, eid)}
                for change, date, rid, eid in solver.diff(duties, result["duties"])
            ]
            context["preview_remaining"] = [
                issue for issue in validator.validate(data, month, result["duties"], history)
                if issue["severity"] in validator.BLOCKING
            ]
            context["has_preview"] = True
        else:
            session.pop("repair_preview", None)
            context["has_preview"] = False
    elif page == "Setup data":
        context["table_names"] = list(db.TABLES)
        context["selected_table"] = request.args.get("table", "employees")
        if context["selected_table"] not in db.TABLES:
            context["selected_table"] = "employees"
        context["table_columns"] = db.TABLES[context["selected_table"]][0]
        context["table_rows"] = data[context["selected_table"]]
        context["table_choices"] = {
            "pod_id": [(row["id"], row["name"]) for row in data["pods"]],
            "lead_id": [(row["id"], row["name"]) for row in data["employees"]],
            "brand_id": [(row["id"], row["name"]) for row in data["brands"]],
            "process_id": [(row["id"], row["name"]) for row in data["processes"]],
            "requirement_id": [(row["id"], _requirement_label(data, row["id"])) for row in data["requirements"]],
            "employee_id": [(row["id"], row["name"]) for row in data["employees"]],
            "calendar": list(rules.CALENDARS),
            "shift": list(rules.SHIFTS),
            "role": ["primary", "backup"],
            "type": ["leave", "comp-off", "unavailable"],
            "status": ["approved", "pending", "rejected"],
            "preferred_off": rules.DAYS + [""],
        }

    return render_template("page.html", **context)


@app.route("/login", methods=["GET", "POST"])
def login():
    secret = os.environ.get("APP_PASSWORD")
    if not secret:
        return redirect(url_for("home"))
    if request.method == "POST":
        entered = request.form.get("password", "")
        if hmac.compare_digest(entered.encode(), secret.encode()):
            session["authed"] = True
            return redirect(url_for("home"))
        flash("Wrong password.", "error")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/export/<kind>")
def export(kind):
    if kind not in ("csv", "xlsx"):
        abort(404)
    if os.environ.get("APP_PASSWORD") and not session.get("authed"):
        return redirect(url_for("login"))
    month = request.args.get("month", "2027-01")
    if month not in [f"2027-{number:02d}" for number in range(1, 13)]:
        abort(400)
    db.init()
    data = db.load()
    employees, requirements = rules.index(data["employees"]), rules.index(data["requirements"])
    pods, dates = rules.index(data["pods"]), rules.month_days(month)
    roster = db.get_roster(month)
    if not roster:
        abort(404)
    duties = roster["duties"]
    status = validator.employee_status(data, month, duties)
    grid = _grid_rows(data, list(employees), status, dates, duties, employees, pods)
    detail = [
        {"Date": date, "Employee": _name(employees, eid), "Brand / process": _requirement_label(data, rid),
         "Shift": requirements[rid]["shift"] if rid in requirements else "", "Source": source}
        for date, rid, eid, source in duties
    ]
    issue_rows = validator.validate(data, month, duties, _history(month))
    if kind == "csv":
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=list(grid[0]) if grid else [])
        writer.writeheader()
        writer.writerows(grid)
        return send_file(
            io.BytesIO(output.getvalue().encode("utf-8-sig")), mimetype="text/csv",
            as_attachment=True, download_name=f"roster-{month}.csv",
        )
    workbook = Workbook()
    for name, rows in (
        ("Roster", grid), ("Duties", detail), ("Issues", issue_rows),
    ):
        sheet = workbook.active if name == "Roster" else workbook.create_sheet(name)
        sheet.title = name
        if rows:
            headers = list(rows[0])
            sheet.append(headers)
            for row in rows:
                sheet.append([
                    "'" + value if isinstance(value, str) and value[:1] in "=+-@" else value
                    for value in (row.get(header) for header in headers)
                ])
    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    return send_file(
        output, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True, download_name=f"roster-{month}.xlsx",
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), debug=False)
