# Smart Roster Management System

Monthly roster planning across brands, processes and pods. Python, Flask, server-rendered HTML/CSS, SQLite, and Google OR-Tools (CP-SAT).

## Run locally
Python 3.11 or newer.

    python -m venv .venv
    .venv\Scripts\activate           # Windows
    pip install -r requirements.txt
    python -m backend.app

Open <http://127.0.0.1:5000>.
The older root-level entry point remains available with `python app.py`.

Tests: `pip install pytest && python -m pytest`

Environment variables (optional; set them in your shell or host, the app does not read `.env` itself):
`APP_PASSWORD` protects the app, `FLASK_SECRET_KEY` signs browser sessions, `ROSTER_DB` sets the database path, and `PORT` sets the local server port.
On Vercel, the default SQLite file is placed in `/tmp` because the deployed project directory is read-only. Vercel's temporary filesystem is not durable, so use an external database for data that must survive instance restarts.

## Deploy
Run the Flask app behind a production WSGI server on your hosting platform. Set a persistent `FLASK_SECRET_KEY`, configure `APP_PASSWORD` if needed, and use persistent storage for `ROSTER_DB`.

The development server started by `python app.py` is for local use, not production.

### Vercel
Import this repository with its root directory set to the repository root. Vercel detects the Flask application from `requirements.txt` and the root `app.py`. Configure `FLASK_SECRET_KEY` in the Vercel project settings; set `APP_PASSWORD` if the site should require a password. Redeploy after changing environment variables.

## Try it (January 2027)
1. **Overview** > Generate roster. All required slots are covered.
2. **Handle a change**: record Aditya Verma as unavailable on 20 Jan. Three Fable Kids gaps appear.
3. Set "keep everything before" to 20 Jan > Preview repair > Apply. Backups take over.
4. Now also mark Aarav Mehta, Parth Desai and Simran Kaur unavailable on 20 Jan and repair again. No assigned
   person is left for Fable Kids, so the gap stays flagged.
5. **Conflicts and fixes**: pick the gap, review the suggested cover, apply it.
6. **Overview**: enter an approver and publish.

## Structure
| File | Purpose |
|---|---|
| `backend/app.py` | Backend server entry point |
| `backend/roster/web.py` | Flask routes and server-side actions |
| `backend/roster/rules.py` | Calendar, leave and working-day rules |
| `backend/roster/solver.py` | CP-SAT roster generation and repair |
| `backend/roster/validator.py` | Independent checks and day statuses |
| `backend/roster/resolver.py` | Cover recommendations |
| `backend/roster/db.py` | SQLite schema and integrity checks |
| `backend/roster/seed.py` | Sample data: 36 employees, 5 pods, 30 brands |
| `frontend/templates/` | Server-rendered HTML pages |
| `frontend/static/styles.css` | Frontend styles |
| `app.py` | Compatibility server entry point |

## Assumptions
- Everyone works at most 6 days a week (configurable, 1-6) and never more than 6 days in a row.
- `load` is the share of a person's day one brand process takes; a day's total cannot exceed `capacity`.
- A person works one shift type (General, Morning, Evening) per day.
- `min_staff` is per process per day; `special_min` overrides it by weekday (`Mon=2`).
- "80% single-owner" refers to the primary owner. Each also has named backups, because one person
  cannot cover a 7-day operation and still get a weekly off.
- A public holiday closes processes on the `NO_PH` and `NO_SUN_PH` calendars. Working a holiday counts
  as a comp-off earned; granting it is a manual leave entry.
- Only approved leave blocks scheduling. Pending leave raises a warning.
- Holidays, names and brands are fictional sample data.

## Approach and decisions

### 1. Data model
`pods`, `employees`, `brands`, `processes` are master tables. A **requirement** is one brand + one process
with its own calendar, shift, staffing and load. An **assignment** links an employee to a requirement as
primary or backup (many-to-many). Leaves and holidays are separate. A roster is a list of duties
`(date, requirement, employee, source)`, stored per month with locks and draft/published status.
The operating calendar belongs to the requirement; weekly limits and preferences belong to the employee.

### 2. Generation and validation
CP-SAT has one yes/no variable per (employee, requirement, day). Hard constraints: leave, calendar,
assignment, capacity, shift, weekly cap, consecutive days (carried over from the previous month).
Coverage is a shortage variable with a very large penalty, so an impossible month still yields a roster
with visible gaps. Smaller weights prefer primaries, honour preferred offs, spread Sundays and, during
repair, avoid moving people. A separate validator that shares only the basic rules then checks the result,
and the same validator checks manual edits.

### 3. Single-resource and shared brands
There is no special case. A single-owner brand is a requirement set with one primary; a shared brand has
several primaries, possibly on one process with `min_staff` above 1. Coverage is counted per process per day,
so if one of three people is away the check is whether the remaining eligible people still meet each minimum.

### 4. The owner of all processes is unavailable
The validator raises a coverage gap for each process and says why each assignee cannot take it. Repair moves
the work to backups if they have room. If none can, the gap stays, and the app lists people on the same brand,
process or pod, showing whether adding them breaks a rule. The manager decides.

### 5. Conflicts and insufficient staffing
Mandatory rules beat preferences. Coverage never overrides leave or the weekly off automatically: it is flagged
CRITICAL. Publishing with open issues requires a written override reason, which is logged.
Set-up risks (too few people for a process) are shown before generating.

### 6. Automated versus manual
Automated: assignment of days, detection, cover suggestions, repair proposals. Manual: approving leave,
assigning outside the regular team, accepting rule exceptions, applying repairs from the change screen,
publishing. These depend on context the data does not hold, such as who knows the client.

### 7. If team and brand count doubled
Move to PostgreSQL with row-level updates and version checks, add real user accounts and roles, run the solver
as a background job, solve independent groups of brands separately, and paginate the grids.

### 8. With one more week
1. Persistent hosted database and logins for pod leads and managers, with approval steps.
2. Partial-day leave and real shift times.
3. Skills and brand training records to rank cover suggestions.
4. Holiday calendars per brand and tracked comp-off balances.
5. Notifications when a published roster changes, and side-by-side plan comparison.

## Known limits
- Saving setup tables replaces them as a whole; two people editing at once can overwrite each other.
- Repair uses only assigned people; outside cover is always a manual choice.
- "Approved by" is typed text, not an authenticated identity.
