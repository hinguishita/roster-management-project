import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.roster import db, resolver, rules, seed, solver, validator  # noqa: E402

MONTH = "2027-01"


@pytest.fixture(scope="module")
def data():
    return seed.build()


@pytest.fixture(scope="module")
def base(data):
    return solver.generate(data, MONTH)


def blocking(issues):
    return [i for i in issues if i["severity"] in validator.BLOCKING]


def add_leave(data, emp, start, end):
    leave = dict(id="LX", employee_id=emp, start=start, end=end, type="unavailable",
                 status="approved", note="")
    return dict(data, leaves=data["leaves"] + [leave])


def test_sample_data_shape(data):
    assert db.check(data) == []
    assert len(data["employees"]) >= 30
    people = {}
    for a in data["assignments"]:
        if a["role"] == "primary":
            brand = rules.index(data["requirements"])[a["requirement_id"]]["brand_id"]
            people.setdefault(brand, set()).add(a["employee_id"])
    single = sum(len(v) == 1 for v in people.values())
    assert single / len(people) == 0.8
    assert all(len(v) in (1, 2, 3) for v in people.values())


def test_generated_month_is_valid(data, base):
    assert base["shortage"] == 0
    assert blocking(validator.validate(data, MONTH, base["duties"])) == []


def test_leave_is_never_overridden(data, base):
    for date, _, eid, _ in base["duties"]:
        assert not rules.leave_on(data, eid, date)


def test_next_month_respects_carry_over(data, base):
    nxt = solver.generate(data, "2027-02", history_duties=base["duties"])
    issues = validator.validate(data, "2027-02", nxt["duties"], base["duties"])
    assert not [i for i in issues if i["type"] == "No weekly off"]


def test_repair_is_local_and_keeps_the_past(data, base):
    changed = add_leave(data, "E11", "2027-01-20", "2027-01-20")
    fixed = solver.generate(changed, MONTH, previous=base["duties"], from_date="2027-01-18")
    before = [d for d in base["duties"] if d[0] < "2027-01-18"]
    assert [d for d in fixed["duties"] if d[0] < "2027-01-18"] == before
    assert not any(d[0] == "2027-01-20" and d[2] == "E11" for d in fixed["duties"])
    assert fixed["shortage"] == 0
    assert len(solver.diff(base["duties"], fixed["duties"])) < len(base["duties"]) * 0.1


def test_gap_is_reported_with_reason_and_resolutions(data, base):
    brand_req = next(r for r in data["requirements"] if r["brand_id"] == "B11")
    people = [a["employee_id"] for a in data["assignments"] if a["requirement_id"] == brand_req["id"]]
    changed = data
    for eid in people:
        changed = add_leave(changed, eid, "2027-01-09", "2027-01-09")
    fixed = solver.generate(changed, MONTH, previous=base["duties"])
    gaps = [i for i in validator.validate(changed, MONTH, fixed["duties"]) if i["type"] == "Coverage gap"]
    assert gaps and "Aditya Verma (primary): unavailable" in gaps[0]["message"]
    options = resolver.recommend(changed, MONTH, fixed["duties"], "2027-01-09", gaps[0]["requirement_id"])
    assert any(o["clean"] for o in options)


def test_validator_catches_bad_manual_edits(data, base):
    bad = base["duties"] + [["2027-01-11", "R001", "E11", "manual"]]  # on leave, not assigned
    kinds = {i["type"] for i in validator.validate(data, MONTH, bad)}
    assert {"Works during leave", "Not assigned"} <= kinds


def test_locked_day_off_survives_regeneration(data, base):
    date, _, eid, _ = base["duties"][0]
    kept = [d for d in base["duties"] if not (d[0] == date and d[2] == eid)]
    again = solver.generate(data, MONTH, previous=kept, locks=[[eid, date]])
    assert not any(d[0] == date and d[2] == eid for d in again["duties"])


def test_database_rejects_dangling_references(data):
    broken = dict(data, employees=data["employees"][1:])
    assert db.check(broken)
