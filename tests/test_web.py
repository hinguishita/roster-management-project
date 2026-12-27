import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.roster import db, web  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "roster.sqlite3"))
    web.app.config.update(TESTING=True, SECRET_KEY="test-session-key")
    with web.app.test_client() as test_client:
        yield test_client


@pytest.mark.parametrize(
    "page",
    ["Overview", "Roster views", "Conflicts and fixes", "Edit a day", "Handle a change", "Setup data"],
)
def test_server_rendered_pages_load(client, page):
    response = client.get("/", query_string={"page": page})
    assert response.status_code == 200
    assert b"<!doctype html>" in response.data
    assert b"/static/styles.css" in response.data
    assert client.get("/static/styles.css").status_code == 200


def test_roster_generation_action_uses_solver_and_persists(client, monkeypatch):
    monkeypatch.setattr(web.validator, "validate", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        web.solver, "generate",
        lambda *args, **kwargs: {"duties": [], "seconds": 0.1, "shortage": 0},
    )
    response = client.post(
        "/", query_string={"page": "Overview", "month": "2027-01"},
        data={"action": "generate"},
    )
    assert response.status_code == 302
    assert db.get_roster("2027-01")["duties"] == []
    overview = client.get("/")
    assert b"Roster for January 2027" in overview.data
    data = db.load()
    routes = [
        {"view": "Company"},
        {"view": "Pod", "selected": data["pods"][0]["id"]},
        {"view": "Brand", "selected": data["brands"][0]["id"]},
        {"view": "Process", "selected": data["processes"][0]["id"]},
        {"view": "Employee", "selected": data["employees"][0]["id"]},
        {"view": "Day", "date": "2027-01-01"},
    ]
    for selection in routes:
        page = client.get("/", query_string={"page": "Roster views", **selection})
        assert page.status_code == 200
    assert client.get("/", query_string={"page": "Conflicts and fixes"}).status_code == 200
    assert client.get("/", query_string={"page": "Edit a day"}).status_code == 200
    assert client.get("/", query_string={"page": "Handle a change"}).status_code == 200
    assert client.get("/export/csv").status_code == 200
    assert client.get("/export/xlsx").status_code == 200


def test_password_gate_requires_login(client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "test-password")
    protected = client.get("/")
    assert protected.status_code == 302
    assert "/login" in protected.headers["Location"]

    denied = client.post("/login", data={"password": "wrong"})
    assert denied.status_code == 200
    assert b"Wrong password." in denied.data

    accepted = client.post("/login", data={"password": "test-password"})
    assert accepted.status_code == 302
    assert client.get("/").status_code == 200


def test_vercel_uses_writable_temporary_database(monkeypatch, tmp_path):
    monkeypatch.delenv("ROSTER_DB", raising=False)
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setattr(db.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", db._default_db_path())

    assert db.DB_PATH == os.path.join(str(tmp_path), "smart-roster.db")
    db.init()
    assert db.load()["employees"]


def test_setup_form_persists_table_edits(client):
    client.get("/", query_string={"page": "Setup data"})
    data = db.load()
    brands = data["brands"]
    payload = {"action": "save-table", "table": "brands"}
    for index, row in enumerate(brands):
        for column in db.TABLES["brands"][0]:
            payload[f"row_{index}_{column}"] = row[column] or ""
    expected = brands[0]["name"] + " Updated"
    payload["row_0_name"] = expected

    response = client.post(
        "/", query_string={"page": "Setup data", "month": "2027-01"}, data=payload
    )
    assert response.status_code == 302
    assert db.load()["brands"][0]["name"] == expected
