"""ONE-197 (A3): AI writes the review-ask message; stale review asks close by themselves after STALE_DAYS."""
from datetime import UTC, datetime, timedelta

import agent_staff
import pytest
import review_asks
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_agent_staff139 import actx, enable  # noqa: F401  (fixture)
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)
from test_review_asks101 import asks, case_of, open_due, shop

URL = "https://g.page/r/thu-review"


@pytest.fixture
def qctx(actx):  # noqa: F811
    yield actx
    with actx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("case_drafts", "case_events", "cases", "review_asks", "review_settings", "inquiries"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), actx)


def set_url(ctx, url=URL):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        review_asks.set_review_url(c, ctx["a"], ctx["owner"], url)


def run(ctx):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return agent_staff.run(c, ctx["a"])


def drafts_of(ctx, case_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM case_drafts WHERE case_id=:c"), {"c": case_id}).mappings().all()


def test_nc_197_01_ai_writes_the_ask_and_sent_records_asked(qctx):
    set_url(qctx)
    assert enable(qctx["client"], "sales").status_code == 200
    shop(qctx)
    open_due(qctx)
    a = asks(qctx)["KH02"]
    assert case_of(qctx, a["id"])["assignee_type"] is None  # waits for the agent, not the owner
    run(qctx)
    row = case_of(qctx, a["id"])
    assert (row["assignee_type"], row["assignee_id"]) == ("agent", qctx["sales_agent"])
    [d] = drafts_of(qctx, row["id"])
    assert d["template_key"] == "review_ask.ask" and URL in d["body"] and "Công ty Phú Mỹ" in d["body"]
    r = qctx["client"].post("/org/agent-staff/drafts/decide", json={"ids": [str(d["id"])], "decision": "sent"})
    assert r.status_code == 200 and r.json()["sent"] == 1, r.text
    row = case_of(qctx, a["id"])
    assert (row["status"], row["outcome_code"]) == ("done", "asked")
    assert asks(qctx)["KH02"]["result"] == "asked"


def test_nc_197_02_no_review_link_owner_gets_it(qctx):
    enable(qctx["client"], "sales")
    shop(qctx)
    open_due(qctx)
    run(qctx)
    row = case_of(qctx, asks(qctx)["KH02"]["id"])
    assert (row["assignee_type"], row["assignee_id"]) == ("user", qctx["owner"])
    assert drafts_of(qctx, row["id"]) == []


def test_nc_197_03_ai_off_owner_gets_it_at_once(qctx):
    shop(qctx)
    open_due(qctx)
    row = case_of(qctx, asks(qctx)["KH02"]["id"])
    assert (row["assignee_type"], row["assignee_id"]) == ("user", qctx["owner"])


def test_nc_197_04_stale_asks_close_and_free_room(qctx):
    shop(qctx)
    assert open_due(qctx) == 2
    later = datetime.now(UTC) + timedelta(days=review_asks.STALE_DAYS, hours=1)
    open_due(qctx, later)
    for code in ("KH01", "KH02"):
        a = asks(qctx)[code]
        row = case_of(qctx, a["id"])
        assert (a["result"], row["status"], row["outcome_code"]) == ("not_needed", "done", "not_needed")
        assert "tự đóng" in a["result_note"]
    with qctx["admin"].connect() as c:
        assert c.scalar(text("""SELECT metadata->>'count' FROM audit_events WHERE organization_id=:a
          AND action='review_ask.expire'"""), qctx) == "2"


def test_nc_197_05_fresh_asks_stay_open(qctx):
    shop(qctx)
    open_due(qctx)
    open_due(qctx, datetime.now(UTC) + timedelta(days=review_asks.STALE_DAYS - 1))
    assert {a["result"] for a in asks(qctx).values()} == {"pending"}
