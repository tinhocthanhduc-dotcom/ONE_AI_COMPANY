"""ONE-195 (A1): the owner ticks several AI-written messages and sends them all through the app's Zalo at once."""
import uuid

import agent_staff
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_agent_staff139 import actx, as_role, case_for, drafts, open_due, seed  # noqa: F401  (fixture)
from test_app_outbox153 import app_get, connect, octx, ready  # noqa: F401  (fixture)
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)


def many(ctx, ids):
    return sign_in(ctx).post("/org/agent-staff/drafts/zalo", json={"ids": [str(i) for i in ids]})


def second(ctx):
    """One more overdue debt, of a customer the sales app has no code for."""
    debt = seed(ctx)
    open_due(ctx)
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        agent_staff.run(c, ctx["a"])
    row = case_for(ctx, debt)
    [d] = drafts(ctx, row["id"])
    return d


def test_nc_195_01_ticked_drafts_go_together_others_stay_with_the_owner(octx):  # noqa: F811
    app = connect(octx)
    _debt, _row, d1 = ready(octx)
    d2 = second(octx)
    r = many(octx, [d1["id"], d2["id"]])
    assert r.status_code == 200, r.text
    assert r.json() == {"queued": 1, "skipped": {"no_customer": 1}}
    items = app_get(octx, app["key"]).json()["items"]
    assert [i["text"] for i in items] == [d1["body"]]
    page = {d["id"]: d for d in sign_in(octx).get("/org/agent-staff").json()["drafts"]}
    assert page[str(d1["id"])]["zalo"] == "claimed" and page[str(d2["id"])]["zalo"] is None
    # Again: the first is already with the app, nothing goes twice.
    assert many(octx, [d1["id"]]).json() == {"queued": 0, "skipped": {"queued": 1}}
    with octx["admin"].connect() as c:
        meta = c.scalar(text("""SELECT metadata FROM audit_events WHERE organization_id=:a
          AND action='app_outbox.queue_many' ORDER BY created_at LIMIT 1"""), octx)
    assert meta == {"queued": 1, "skipped": 1, "reasons": ["no_customer"]}


def test_nc_195_02_no_app_refuses_and_bad_lists_are_rejected(octx):  # noqa: F811
    _debt, _row, d = ready(octx)
    assert many(octx, [d["id"]]).status_code == 409  # no sending app connected
    connect(octx)
    assert many(octx, [d["id"], d["id"]]).status_code == 422
    assert many(octx, []).status_code == 422
    assert many(octx, [d["id"]] * 51).status_code == 422


def test_nc_195_03_unknown_or_decided_drafts_are_skipped_not_errors(octx):  # noqa: F811
    connect(octx)
    _debt, _row, d = ready(octx)
    assert sign_in(octx).post("/org/agent-staff/drafts/decide",
                              json={"ids": [str(d["id"])], "decision": "sent"}).status_code == 200
    r = many(octx, [d["id"], uuid.uuid4()])
    assert r.status_code == 200 and r.json()["queued"] == 0
    assert sum(r.json()["skipped"].values()) == 2


def test_nc_195_04_only_the_owner(octx):  # noqa: F811
    connect(octx)
    _debt, _row, d = ready(octx)
    for role in ("admin", "operator", "viewer"):
        other = as_role(octx, role)
        assert other.post("/org/agent-staff/drafts/zalo", json={"ids": [str(d["id"])]}).status_code == 403, role
