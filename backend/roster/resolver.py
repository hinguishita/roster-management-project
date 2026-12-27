"""Backup recommendations for a coverage gap. The manager chooses; nothing is auto-applied."""
from __future__ import annotations

from . import rules
from .validator import BLOCKING, validate


def recommend(data, month, duties, date, rid, history_duties=None, limit=8):
    reqs = rules.index(data["requirements"])
    req = reqs[rid]
    role = {(a["employee_id"], a["requirement_id"]): a["role"] for a in data["assignments"]}
    same_process = {a["employee_id"] for a in data["assignments"]
                    if reqs[a["requirement_id"]]["process_id"] == req["process_id"]}
    same_brand = {a["employee_id"] for a in data["assignments"]
                  if reqs[a["requirement_id"]]["brand_id"] == req["brand_id"]}
    pods_on_brand = {e["pod_id"] for e in data["employees"] if e["id"] in same_brand}

    def key(i):
        return (i["type"], i["employee_id"], i["date"], i["message"])

    base = {key(i) for i in validate(data, month, duties, history_duties)}
    out = []
    for emp in data["employees"]:
        eid = emp["id"]
        if [date, rid, eid] in [d[:3] for d in duties] or rules.leave_on(data, eid, date):
            continue
        if (eid, rid) in role:
            rank, fit = 0, f"assigned {role[eid, rid]}"
        elif eid in same_brand:
            rank, fit = 1, "works on this brand"
        elif eid in same_process:
            rank, fit = 2, "handles this process elsewhere"
        elif emp["pod_id"] in pods_on_brand:
            rank, fit = 3, "same pod (needs briefing)"
        else:
            continue
        trial = duties + [[date, rid, eid, "cover"]]
        problems = [i for i in validate(data, month, trial, history_duties)
                    if i["severity"] in BLOCKING and i["employee_id"] == eid and key(i) not in base]
        load = sum(reqs[r]["load"] for d, r, e, _ in duties if e == eid and d == date and r in reqs)
        out.append(dict(employee_id=eid, name=emp["name"], fit=fit, clean=not problems,
                        load_after=load + req["load"], rank=rank,
                        note="No rule broken" if not problems
                        else "; ".join(sorted({p["type"] for p in problems}))))
    out.sort(key=lambda c: (not c["clean"], c["rank"], c["load_after"], c["name"]))
    return out[:limit]
