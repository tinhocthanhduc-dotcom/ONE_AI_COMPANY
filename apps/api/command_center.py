"""CEO Command Center (ONE-185, CC1): the whole company on one screen, managed by exception.

One read for the "Hôm nay" page: every open Việc sorted into one state, progress by department this month,
the month's goals and KPIs, money (revenue so far, overdue debt), approvals waiting, and the short list of
Việc that need the signed-in person (waiting for the owner after three escalations, or waiting for their
acceptance). Everything is counted by code from one read-only snapshot; nothing is changed, no model is called.

States of an open Việc (exactly one each, first match wins):
- exception: escalated three times, waiting for the owner (cases.escalation >= 3);
- accept: on an acceptance step (the step hands the case back to whoever opened it, assign_to="creator");
- unassigned: a step people do (level person/B/C) with nobody assigned;
- waiting: a step the system does or watches (level A/A+), e.g. waiting for a payment or a promised day;
- doing: everything else.
"Overdue" is counted on top of the state (the current step is past its deadline).

Completion of a department = Việc done this month / (done this month + still open). It is a work figure,
not the goal: the goal percent comes from the month's revenue goal (kpis.build), shown apart (ADR-0007 D4).
Admin+ only (titles of Việc and sales figures).
"""
from datetime import timedelta

import biz_metrics
import cases_api  # imports every module that registers a process; step_keys()
import kpis
import owner_requests
import processes
import system_health
from fastapi import APIRouter, Request
from sqlalchemy import text
from tenant import TenantContext

router = APIRouter(prefix="/org/command-center")
STATES = ("exception", "accept", "unassigned", "waiting", "doing")
SYSTEM_LEVELS = ("A", "A+")
MAX_NEEDS = 8
MAX_SCAN = 200
MAX_BEHIND = 5


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


def state_of(process_key, step_key, *, unassigned, escalation):
    """One state for an open Việc (see the module docstring). Unknown process or step: people's work."""
    if escalation >= 3:
        return "exception"
    process = processes.get(process_key)
    step = process.step(step_key) if process is not None else None
    if step is not None and step.assign_to == "creator":
        return "accept"
    if step is not None and step.level in SYSTEM_LEVELS:
        return "waiting"
    return "unassigned" if unassigned else "doing"


def percent(part, whole):
    return part * 100 // whole if whole else None


def _cases(conn, month_start, tz):
    totals = dict.fromkeys(("open", "overdue", "late", "done_month", *STATES), 0)
    departments = {}

    def dept(key):
        return departments.setdefault(key, {"key": key, "name": processes.DEPARTMENT_NAMES.get(key, key), "open": 0,
                                            "overdue": 0, "late": 0, "done_month": 0, "exception": 0})

    rows = conn.execute(text("""SELECT process_key, step_key, department, assignee_type IS NULL AS unassigned,
        least(escalation, 3) AS escalation, coalesce(step_due_at < now(), false) AS overdue, count(*) AS n
      FROM cases WHERE status = 'open' GROUP BY 1, 2, 3, 4, 5, 6""")).mappings()
    for r in rows:
        n = int(r["n"])
        state = state_of(r["process_key"], r["step_key"], unassigned=r["unassigned"], escalation=r["escalation"])
        totals[state] += n
        totals["open"] += n
        d = dept(r["department"])
        d["open"] += n
        if state == "exception":
            d["exception"] += n
        if r["overdue"]:
            totals["overdue"] += n
            d["overdue"] += n
            if state != "exception":  # ONE-198 (A4): late and still followed by ONE, not yet the owner's
                totals["late"] += n
                d["late"] += n
    done = conn.execute(text("""SELECT department, count(*) AS n FROM cases
      WHERE status = 'done' AND closed_at >= (CAST(:m AS date)::timestamp AT TIME ZONE :tz) GROUP BY 1"""),
                        {"m": month_start, "tz": tz}).mappings()
    for r in done:
        totals["done_month"] += int(r["n"])
        dept(r["department"])["done_month"] += int(r["n"])
    order = {k: i for i, k in enumerate(processes.DEPARTMENTS)}
    out = sorted(departments.values(), key=lambda d: (-d["exception"], -d["late"], -d["open"], order.get(d["key"], 99), d["key"]))
    for d in out:
        d["percent"] = percent(d["done_month"], d["done_month"] + d["open"])
    totals["percent"] = percent(totals["done_month"], totals["done_month"] + totals["open"])
    return totals, out


def _needs(conn, user_id):
    """Việc waiting for the owner, then those waiting for this person's acceptance; most urgent first."""
    rows = conn.execute(text("""SELECT id, title, process_key, step_key, department, escalation, step_due_at,
        coalesce(step_due_at < now(), false) AS overdue
      FROM cases WHERE status = 'open' AND (escalation >= 3 OR (assignee_type = 'user' AND assignee_id = :me
        AND (process_key || '.' || step_key) = ANY(:accept)))
      ORDER BY escalation DESC, step_due_at NULLS LAST, id LIMIT :scan"""),
                        {"me": user_id, "scan": MAX_SCAN, "accept": cases_api.step_keys()[0]}).mappings()
    out = []
    for r in rows:
        state = state_of(r["process_key"], r["step_key"], unassigned=False, escalation=r["escalation"])
        if state not in ("exception", "accept"):
            continue
        process = processes.get(r["process_key"])
        step = process.step(r["step_key"]) if process is not None else None
        out.append({"id": str(r["id"]), "title": r["title"], "state": state,
                    "department_name": processes.DEPARTMENT_NAMES.get(r["department"], r["department"]),
                    "step_title": step.title if step is not None else r["step_key"],
                    "step_due_at": r["step_due_at"].isoformat() if r["step_due_at"] else None, "overdue": r["overdue"]})
        if len(out) == MAX_NEEDS:
            break
    return out


def _goals(month):
    kpi = {k["key"]: k for k in month["kpis"]}
    goal = {g["key"]: g for g in month["goals"]}
    revenue = kpi["sales.revenue"]
    target = goal["revenue"]["target_minor"]
    status = {s: sum(1 for k in month["kpis"] if k["status"] == s) for s in ("on_track", "behind", "no_target", "no_data")}
    behind = [{"key": k["key"], "title": k["title"], "department_name": month["departments"].get(k["department"], ""),
               "unit": k["unit"], "actual": k["actual"], "target": k["target"]}
              for k in month["kpis"] if k["status"] == "behind"][:MAX_BEHIND]
    return {
        "month": month["month"], "days_elapsed": month["days_elapsed"], "days_in_month": month["days_in_month"],
        "revenue": {"actual_minor": revenue["actual"], "projected_minor": revenue["projected"], "target_minor": target,
                    "percent": percent(revenue["actual"], target) if revenue["actual"] is not None else None,
                    "status": revenue["status"]},
        "kpi_status": status, "behind": behind,
        "receivables_overdue_minor": kpi["finance.receivables_overdue"]["actual"],
    }


def build(conn, org, user_id, today=None):
    """The command center for the connection's tenant. Call inside biz_metrics.snapshot_transaction."""
    tz = biz_metrics._timezone(conn)
    today = today or kpis.today_in(tz)
    month_start = today.replace(day=1)
    totals, departments = _cases(conn, month_start, tz)
    approvals = int(conn.scalar(text("""SELECT count(*) FROM approvals
      WHERE status = 'pending' AND (expires_at IS NULL OR expires_at > now())""")))
    goals = _goals(kpis.build(conn, org, month_start, today))
    return {
        "today": today.isoformat(), "timezone": tz, "currency": "VND",
        "cases": totals, "departments": departments, "approvals_pending": approvals,
        "needs_you": _needs(conn, user_id), "needs_you_total": totals["exception"] + _accept_mine(conn, user_id),
        "goals": goals,
        # ONE-186 (CC2): the owner's requests whose Việc are all closed, waiting for his decision.
        "requests_review": dict(zip(("total", "items"), owner_requests.review_waiting(conn), strict=True)),
        "done_since": (today - timedelta(days=today.day - 1)).isoformat(),
        "health": system_health.summary(conn),  # ONE-217: broken parts of ONE itself, first on the page
    }


def _accept_mine(conn, user_id):
    rows = conn.execute(text("""SELECT process_key, step_key, count(*) AS n FROM cases
      WHERE status = 'open' AND escalation < 3 AND assignee_type = 'user' AND assignee_id = :me GROUP BY 1, 2"""),
                        {"me": user_id}).mappings()
    return sum(int(r["n"]) for r in rows
               if state_of(r["process_key"], r["step_key"], unassigned=False, escalation=0) == "accept")


@router.get("")
@access("admin")
def get_command_center(request: Request):
    s = request.state.session
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(s["organization_id"])) as c:
        return build(c, s["organization_id"], s["user_id"])
