"""ONE-145 (DATA-CONTRACT §100): the owner edits an AI-written message or has AI write it again from today's data."""
from uuid import uuid4

import agent_staff
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_agent_staff139 import (
    NAME,
    actx,  # noqa: F401  (fixture)
    case_for,
    drafts,
    enable,
    open_due,
    seed,
    shift,
)
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)
from test_ledger import as_role


def ready(ctx):
    debt = seed(ctx)
    open_due(ctx)
    enable(ctx["client"])
    row = case_for(ctx, debt)
    [d] = drafts(ctx, row["id"])
    return debt, row, d


def edit(client, draft_id, body):
    return client.post(f"/org/agent-staff/drafts/{draft_id}/edit", json={"body": body})


def redraft(client, draft_id):
    return client.post(f"/org/agent-staff/drafts/{draft_id}/redraft")


def test_nc_145_01_edit_keeps_the_agents_text_and_is_what_gets_sent(actx):  # noqa: F811
    _debt, row, d = ready(actx)
    owner = actx["client"]
    r = edit(owner, d["id"], "  Chào anh, em nhắc khoản nợ ạ.  ")
    assert r.status_code == 200 and r.json()["result"] == "edited"
    assert edit(owner, d["id"], "Lần sửa hai").json()["result"] == "edited"
    assert edit(owner, d["id"], "Lần sửa hai").json()["result"] == "unchanged"
    [x] = drafts(actx, row["id"])
    assert x["body"] == "Lần sửa hai" and x["original_body"] == d["body"]
    assert x["edited_by"] == actx["owner"] and x["edited_at"] is not None
    [p] = owner.get("/org/agent-staff").json()["drafts"]
    assert p["body"] == "Lần sửa hai" and p["edited"] is True
    r = owner.post("/org/agent-staff/drafts/decide", json={"ids": [str(d["id"])], "decision": "sent"})
    assert r.json()["sent"] == 1
    assert drafts(actx, row["id"])[0]["body"] == "Lần sửa hai"
    assert edit(owner, d["id"], "Sau khi gửi").status_code == 409
    assert redraft(owner, d["id"]).status_code == 409


def test_nc_145_02_redraft_uses_todays_data_and_replaces_an_edit(actx):  # noqa: F811
    debt, row, d = ready(actx)
    owner = actx["client"]
    assert "1.000.000 đ" in d["body"]
    edit(owner, d["id"], "Bản anh sửa")
    with actx["admin"].begin() as c:
        c.execute(text("UPDATE biz_receivables SET paid_minor = 1000000 WHERE id=:id"), {"id": debt})
    r = redraft(owner, d["id"])
    assert r.status_code == 200 and r.json()["result"] == "redrafted"
    [x] = drafts(actx, row["id"])
    assert "500.000 đ" in x["body"] and NAME in x["body"]
    assert x["edited_at"] is None and x["edited_by"] is None and x["original_body"] == d["body"]
    assert x["template_key"] == d["template_key"] and x["status"] == "pending"


def test_nc_145_03_checks(actx):  # noqa: F811
    _debt, row, d = ready(actx)
    owner = actx["client"]
    assert edit(owner, d["id"], "").status_code == 422
    assert edit(owner, d["id"], "x" * 1501).status_code == 422
    assert edit(owner, d["id"], "   ").status_code == 422
    assert edit(owner, uuid4(), "Chào").status_code == 404
    assert redraft(owner, uuid4()).status_code == 404
    shift(actx, row["id"], step_key="wait1")  # the case moved on: the draft is stale
    assert edit(owner, d["id"], "Chào").status_code == 409
    assert redraft(owner, d["id"]).status_code == 409
    assert drafts(actx, row["id"])[0]["body"] == d["body"]
    with tenant_transaction(engine(), TenantContext(actx["b"])) as c, pytest.raises(agent_staff.DraftError):
        agent_staff.edit(c, actx["b"], d["id"], "Chào", user_id=actx["owner"])
    for role in ("admin", "operator", "viewer"):
        other = as_role(actx, role)
        assert edit(other, d["id"], "Chào").status_code == 403, role
        assert redraft(other, d["id"]).status_code == 403, role


def test_nc_145_04_database_keeps_identity_and_decided_text(actx):  # noqa: F811
    _debt, _row, d = ready(actx)
    with actx["admin"].begin() as c, pytest.raises(DBAPIError, match="identity"):
        c.execute(text("UPDATE case_drafts SET template_key='collect.remind2' WHERE id=:id"), {"id": d["id"]})
    with actx["admin"].begin() as c, pytest.raises(DBAPIError, match="carry a decision"):
        c.execute(text("UPDATE case_drafts SET decided_at=now() WHERE id=:id"), {"id": d["id"]})
    with actx["admin"].begin() as c, pytest.raises(DBAPIError, match="text cannot change"):
        c.execute(text("UPDATE case_drafts SET body='khác', status='sent', decided_at=now() WHERE id=:id"),
                  {"id": d["id"]})
    with actx["admin"].begin() as c:
        c.execute(text("UPDATE case_drafts SET status='skipped', decided_by=:u, decided_at=now() WHERE id=:id"),
                  {"id": d["id"], "u": actx["owner"]})
    with actx["admin"].begin() as c, pytest.raises(DBAPIError, match="already decided"):
        c.execute(text("UPDATE case_drafts SET body='khác' WHERE id=:id"), {"id": d["id"]})
