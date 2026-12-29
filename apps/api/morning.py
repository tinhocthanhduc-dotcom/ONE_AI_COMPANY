"""One screen for the owner's approvals of the morning (ONE-222, DATA-CONTRACT §146).

Gathers what waits for the owner's yes in four lists he can approve several at a time; the customer messages come from
money_cards (ONE-210) on the same page:
- posts: a department app's waiting item it lets the owner approve in one click (ONE-207);
- accept: Việc on an acceptance step, his own or already waiting for the owner, with the result the person wrote;
- requests: his requests to departments whose Việc are all closed;
- subtasks: tasks the CEO agent proposes (approval "ceo.subtask");
- restock (ONE-226): purchase proposals per supplier, the quantities as listed (to change them he opens the Việc).
What needs reading in full (mail, posts sent by ONE itself, A+ rules) and Việc waiting for a real choice are only
counted, with a link to their page: `others` and `exceptions`; so are ONE's plans for the apps (`plans`, ONE-239).

`checked` is the default tick: on only when the screen shows all he needs to say yes (a result was written; every Việc
of the request is done; the whole proposal). Never on for a post (ONE does not hold its text, he opens it in the app)
nor for a purchase (it spends money).

POST approves the ticked ids of one list. Each id goes through the same function as its own page, in its own
transaction, so every check, audit line and limit is the same; one that no longer fits is skipped and stays listed.
Nothing here sends anything outside ONE. Owner only.
"""
from typing import Literal
from uuid import UUID

import action_plans
import agent_staff
import app_decisions
import biz_metrics
import cases_api
import ceo_agent
import connected_apps
import owner_requests
import processes
import restock_api
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter()
MAX_ITEMS = agent_staff.MAX_DECIDE
ACCEPT_OUTCOME = "completed"

POSTS = """FROM app_tasks t
  JOIN cases c ON c.organization_id = t.organization_id AND c.id = t.case_id AND c.status = 'open'
  JOIN connected_apps a ON a.organization_id = t.organization_id AND a.id = t.app_id
    AND a.status = 'active' AND 'tasks.write' = ANY(a.scopes)
  LEFT JOIN LATERAL (SELECT d.status, d.error, d.created_at FROM app_task_decisions d WHERE d.task_id = t.id
    ORDER BY d.created_at DESC LIMIT 1) d ON true
  WHERE t.status = 'open' AND 'approve' = ANY(t.actions)"""
# Pressed and not answered yet; after EXPIRE_HOURS the app is taken as gone quiet and he may press again.
WITH_APP = """coalesce(d.status IN ('pending', 'taken')
  AND d.created_at >= now() - make_interval(hours => :hours), false)"""
ACCEPT = """FROM cases c WHERE c.status = 'open' AND (c.process_key || '.' || c.step_key) = ANY(:accept)
  AND (c.escalation >= 3 OR (c.assignee_type = 'user' AND c.assignee_id = :me))"""
LIVE_APPROVAL = "status = 'pending' AND (expires_at IS NULL OR expires_at > now())"


def access(role):
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main includes this router
    return engine()


def _posts(conn):
    params = {"hours": app_decisions.EXPIRE_HOURS, "limit": MAX_ITEMS}
    waiting, with_app = conn.execute(text(f"""SELECT count(*) FILTER (WHERE NOT {WITH_APP}),
        count(*) FILTER (WHERE {WITH_APP}) {POSTS}"""), params).one()
    rows = conn.execute(text(f"""SELECT c.id, c.title, a.name AS app, a.base_url || t.path AS link,
        coalesce(c.step_due_at < now(), false) AS overdue, d.status, d.error
      {POSTS} AND NOT {WITH_APP} ORDER BY c.step_due_at NULLS LAST, c.id LIMIT :limit"""), params).mappings()
    items = []
    for r in rows:
        error = "expired" if r["status"] in ("pending", "taken") else r["error"] if r["status"] == "failed" else None
        items.append({"id": str(r["id"]), "title": r["title"], "app": r["app"], "link": r["link"],
                      "overdue": r["overdue"], "failed": app_decisions.NOTE_ERRORS.get(error, error), "checked": False})
    return {"total": waiting, "with_app": with_app, "items": items}


def _accept(conn, user_id):
    params = {"accept": cases_api.step_keys()[0], "me": user_id, "limit": MAX_ITEMS}
    total = conn.scalar(text(f"SELECT count(*) {ACCEPT}"), params)
    rows = conn.execute(text(f"""SELECT c.id, c.title, c.department, coalesce(c.step_due_at < now(), false) AS overdue,
        e.note, CASE e.actor_type WHEN 'user' THEN (SELECT m.display_name FROM org_member_directory() m
          WHERE m.user_id = e.actor_id) WHEN 'agent' THEN (SELECT g.role_key FROM agents g WHERE g.id = e.actor_id) END AS by
      FROM (SELECT c.* {ACCEPT}) c
      LEFT JOIN LATERAL (SELECT v.note, v.actor_type, v.actor_id FROM case_events v WHERE v.case_id = c.id
        AND v.kind = 'step' AND v.to_step = c.step_key ORDER BY v.created_at DESC, v.id LIMIT 1) e ON true
      ORDER BY c.escalation DESC, c.step_due_at NULLS LAST, c.id LIMIT :limit"""), params).mappings()
    return {"total": total, "items": [
        {"id": str(r["id"]), "title": r["title"], "overdue": r["overdue"], "result": r["note"] or "", "by": r["by"],
         "department_name": processes.DEPARTMENT_NAMES.get(r["department"], r["department"]),
         "checked": bool((r["note"] or "").strip())} for r in rows]}


def _requests(conn):
    total, waiting = owner_requests.review_waiting(conn, MAX_ITEMS)
    works = {r["id"]: [] for r in waiting}
    for w in conn.execute(text("""SELECT i.request_id, k.title, k.status,
        (SELECT v.note FROM case_events v WHERE v.case_id = k.id AND v.kind IN ('step', 'closed') AND v.note <> ''
          ORDER BY v.created_at DESC, v.id LIMIT 1) AS result
      FROM request_items i JOIN cases k ON k.organization_id = i.organization_id AND k.id = i.case_id
      WHERE i.request_id = ANY(CAST(:ids AS uuid[])) ORDER BY i.created_at, k.id"""), {"ids": list(works)}).mappings():
        works[str(w["request_id"])].append({"title": w["title"], "done": w["status"] == "done", "result": w["result"] or ""})
    return {"total": total, "items": [r | {"works": works[r["id"]], "checked": all(w["done"] for w in works[r["id"]])}
                                      for r in waiting]}


def _subtasks(conn):
    params = {"kind": ceo_agent.ACTION_TYPE, "limit": MAX_ITEMS}
    total = conn.scalar(text(f"SELECT count(*) FROM approvals WHERE {LIVE_APPROVAL} AND action_type = :kind"), params)
    rows = conn.execute(text(f"""SELECT id, action_payload AS p FROM approvals WHERE {LIVE_APPROVAL}
      AND action_type = :kind ORDER BY created_at, id LIMIT :limit"""), params).mappings()
    return {"total": total, "items": [{"id": str(r["id"]), "title": r["p"].get("title"), "role_key": r["p"].get("role_key"),
                                       "brief": r["p"].get("brief"), "checked": True} for r in rows]}


def _restock(conn):
    # The id is the list's, not the Việc's: a list ONE changed after the page was opened is not approved unseen.
    items = [{"id": c["list"]["id"], "case_id": c["id"], "title": c["title"], "total_minor": c["list"]["total_minor"],
              "unpriced": c["list"]["unpriced"], "lines": [{k: x[k] for k in ("code", "label", "quantity", "days_left")}
                                                           for x in c["list"]["lines"]], "checked": False}
             for c in restock_api.open_cases(conn, step="decide") if c["list"]]
    return {"total": len(items), "items": items}


def build(conn, user_id):
    others = conn.scalar(text(f"SELECT count(*) FROM approvals WHERE {LIVE_APPROVAL} AND action_type <> :kind"),
                         {"kind": ceo_agent.ACTION_TYPE})
    exceptions = conn.scalar(text("""SELECT count(*) FROM cases WHERE status = 'open' AND escalation >= 3
      AND NOT (process_key || '.' || step_key) = ANY(:accept)"""), {"accept": cases_api.step_keys()[0]})
    return {"posts": _posts(conn), "accept": _accept(conn, user_id), "requests": _requests(conn),
            "subtasks": _subtasks(conn), "restock": _restock(conn),
            "others": others, "exceptions": exceptions, "plans": action_plans.waiting(conn)}


@router.get("/org/morning")
@access("owner")
def get_morning(request: Request):
    s = request.state.session
    with biz_metrics.snapshot_transaction(_engine(), TenantContext(s["organization_id"])) as c:
        return build(c, s["user_id"])


class Approve(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["posts", "accept", "requests", "subtasks", "restock"]
    ids: list[UUID] = Field(min_length=1, max_length=MAX_ITEMS)


def _is(org, statement, item_id, **params):
    """The id belongs to the list it was ticked in: an id of another kind must never be approved from here."""
    with tenant_transaction(_engine(), TenantContext(org)) as c:
        if not c.scalar(text(statement), {"id": item_id} | params):
            raise HTTPException(409, "kind")


def _approve(kind, item_id, request):
    import main  # imported late: main includes this router
    org = request.state.session["organization_id"]
    if kind == "posts":
        cases_api.app_decision(item_id, cases_api.AppDecision(action=connected_apps.ACTIONS[0]), request)
    elif kind == "accept":
        _is(org, "SELECT 1 FROM cases WHERE id = :id AND (process_key || '.' || step_key) = ANY(:accept)", item_id,
            accept=cases_api.step_keys()[0])
        cases_api.advance_case(item_id, cases_api.CaseAdvance(to_step=processes.DONE, outcome=ACCEPT_OUTCOME), request)
    elif kind == "requests":
        owner_requests.decide(item_id, owner_requests.Decide(verdict="accept"), request)
    elif kind == "restock":
        restock_api.approve_list(item_id, request)
    else:
        _is(org, "SELECT 1 FROM approvals WHERE id = :id AND action_type = :kind", item_id, kind=ceo_agent.ACTION_TYPE)
        main.decide_approval(item_id, main.ApprovalDecision(decision="approved"), request)


@router.post("/org/morning/approve")
@access("owner")
def approve(body: Approve, request: Request):
    if len(set(body.ids)) != len(body.ids):
        raise HTTPException(422, "ids")
    done = 0
    for item_id in body.ids:
        try:
            _approve(body.kind, item_id, request)
            done += 1
        except HTTPException as error:
            if error.status_code >= 500:
                raise
    return {"done": done, "skipped": len(body.ids) - done}
