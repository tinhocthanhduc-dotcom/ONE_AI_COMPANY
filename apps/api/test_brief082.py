"""ONE-082 (ADR-0007 C04 PR1): morning brief and end-of-day wrap-up, computed by code and stored once."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import briefing
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_ledger import as_role


@pytest.fixture
def bctx(context):  # noqa: F811
    yield context
    with context["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("daily_briefs", "app_outbox", "collection_subjects", "case_events", "cases", "goals", "kpi_targets"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), context)


def create(client, title, **extra):
    r = client.post("/org/cases", json={"process": "manual", "title": title, "department": "sales"} | extra)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def set_case(ctx, case_id, **values):
    sets = ", ".join(f"{k}=:{k}" for k in values)
    with ctx["admin"].begin() as c:
        c.execute(text(f"UPDATE cases SET {sets}, version=version+1 WHERE id=:id"), values | {"id": case_id})


def seed(ctx):
    owner = sign_in(ctx)
    me = {"type": "user", "id": str(ctx["owner"])}
    past = datetime.now(UTC) - timedelta(hours=2)
    ids = {
        "exception": create(owner, "Thu nợ công ty X", assignee=me),
        "escalated": create(owner, "Gọi lại khách Y", assignee=me),
        "overdue": create(owner, "Giao mực Z", assignee=me),
        "unassigned": create(owner, "Báo giá máy in"),
        "today": create(owner, "Kiểm kho cuối ngày", assignee=me),
    }
    set_case(ctx, ids["exception"], escalation=3, step_due_at=past)
    set_case(ctx, ids["escalated"], escalation=2, step_due_at=past)
    set_case(ctx, ids["overdue"], step_due_at=past)
    now = datetime.now(briefing.ZoneInfo(briefing.TZ))
    end_of_day = now.replace(hour=23, minute=59, second=59, microsecond=0)
    set_case(ctx, ids["today"], step_due_at=min(now + timedelta(minutes=10), end_of_day))  # later today, not overdue
    return ids


def test_nc_082_01_live_morning_brief_by_code(bctx):
    ids = seed(bctx)
    owner = bctx["client"]
    r = owner.get("/org/briefs/live/morning")
    assert r.status_code == 200, r.text
    b = r.json()["brief"]
    assert b["kind"] == "morning" and b["live"] and b["timezone"] == "Asia/Ho_Chi_Minh"
    assert [h["key"] for h in b["headline"]] == ["sales.revenue", "finance.receivables_overdue", "ceo.cases_overdue"]
    assert [c["id"] for c in b["exceptions"]] == [ids["exception"]]
    assert [c["id"] for c in b["escalated"]] == [ids["escalated"]]
    assert [c["id"] for c in b["overdue"]] == [ids["overdue"]]  # escalated ones are listed above, not twice
    assert [c["id"] for c in b["unassigned"]] == [ids["unassigned"]]
    assert b["counts"] == {"exceptions": 1, "escalated": 1, "overdue": 3, "unassigned": 1, "open": 5, "approvals": 0}
    assert sum(t["cases"] for t in b["today"]) == 1 and b["today"][0]["who"] == "Owner"
    keys = [a["key"] for a in b["next_actions"]]
    assert keys == ["exceptions", "escalated", "unassigned", "no_goals", "overdue"]
    assert b["next_actions"][0]["text"].startswith("Có 1 Việc chờ anh/chị xử lý")


def test_nc_082_02_store_once_immutable_and_tenant_only(bctx):
    seed(bctx)
    assert briefing.store(engine(), bctx["a"], "morning") is True
    assert briefing.store(engine(), bctx["a"], "morning") is False
    body = bctx["client"].get("/org/briefs", params={"kind": "morning"}).json()
    assert body["brief"]["kind"] == "morning" and body["brief"]["stored_at"] and len(body["days"]) == 1
    assert body["brief"]["counts"]["exceptions"] == 1
    assert bctx["client"].get("/org/briefs", params={"kind": "evening"}).json()["brief"] is None
    assert bctx["client"].get("/org/briefs", params={"kind": "noon"}).status_code == 422
    with tenant_transaction(engine(), TenantContext(bctx["a"])) as c:
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(text("UPDATE daily_briefs SET document = '{}'::jsonb"))
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(text("DELETE FROM daily_briefs"))
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(text("""INSERT INTO daily_briefs(id, organization_id, day, kind, document)
              VALUES (:id, :b, current_date, 'morning', '{}'::jsonb)"""), {"id": uuid4(), "b": bctx["b"]})
    with tenant_transaction(engine(), TenantContext(bctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM daily_briefs")) == 0


def test_nc_082_03_evening_wrap_up(bctx):
    owner = sign_in(bctx)
    me = {"type": "user", "id": str(bctx["owner"])}
    late = create(owner, "Việc trễ", assignee=me)
    set_case(bctx, late, step_due_at=datetime.now(UTC) - timedelta(minutes=5), step_key="check")
    assert owner.post(f"/org/cases/{late}/advance", json={"to_step": "done", "outcome": "completed"}).status_code == 200
    create(owner, "Việc mới", assignee=me)
    b = owner.get("/org/briefs/live/evening").json()["brief"]
    c = b["counts"]
    assert (c["closed"], c["closed_late"], c["opened"], c["open"]) == (1, 1, 2, 1)
    assert len(b["carry_over"]) == 1  # the new case is due within 24 hours


def test_nc_082_04_admin_only_and_due_discovery(bctx):
    seed(bctx)
    viewer = as_role(bctx, "operator")
    assert viewer.get("/org/briefs/live/morning").status_code == 403
    assert viewer.get("/org/briefs").status_code == 403
    owner = sign_in(bctx)
    assert owner.get("/org/briefs/live/noon").status_code == 422
    after = briefing.now_vn().time() >= briefing.KINDS["morning"]
    assert (bctx["a"] in briefing.due_organizations(engine(), "morning")) == after
    briefing.store(engine(), bctx["a"], "morning")
    assert bctx["a"] not in briefing.due_organizations(engine(), "morning")
    assert briefing.due_organizations(engine(), "noon") == []
