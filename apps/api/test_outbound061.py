"""ONE-061: outbound.* is system-only on POST /org/approvals; the daily limit holds when owners approve at once."""
import threading
from uuid import UUID

import pytest
from approvals import create_approval
from fastapi.testclient import TestClient
from main import app, engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_approvals import actx as approval_context
from test_approvals import context as auth_context
from test_approvals import login
from test_outbound042 import decide, outbound_rows
from test_outbound042 import octx as outbound_context

context = auth_context
actx = approval_context
octx = outbound_context
PAYLOAD = {"to": "khach@example.com", "subject": "Báo giá", "body": "Chào anh."}


def ask(client, ctx, action_type):
    return client.post("/org/approvals", json={"task_id": ctx["task"], "action_type": action_type, "action_payload": PAYLOAD})


def approval_count(ctx):
    with ctx["admin"].connect() as c:
        return c.scalar(text("SELECT count(*) FROM approvals WHERE organization_id=:o"), {"o": ctx["a"]})


@pytest.mark.parametrize("action_type", ["outbound.email", "outbound.zalo", "outbound.post", "outbound.facebook",
                                         "outbound.wordpress", "outbound.email_bulk"])
def test_nc_061_01_users_cannot_request_outbound(octx, action_type):
    ctx = octx
    before = approval_count(ctx)
    # ONE-046 (debt from review #109 L1): admin is refused too. admin2 is the viewer member promoted to
    # admin by octx, so check it before that member becomes an operator below.
    me = ctx["admin2"].get("/me").json()
    assert me["role"] == "admin"
    for client in (ctx["admin2"], ctx["owner_client"]):
        result = ask(client, ctx, action_type)
        assert result.status_code == 403 and result.json()["detail"] == "Action type is reserved for the system"
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='operator' WHERE id=:id"), {"id": ctx["member_viewer"]})
    operator = login(ctx, ctx["email_viewer"])
    result = ask(operator, ctx, action_type)
    assert result.status_code == 403 and result.json()["detail"] == "Action type is reserved for the system"
    assert approval_count(ctx) == before
    # Other types stay open to operators; the outbound route is prepare (admin+), not this one.
    assert ask(operator, ctx, "test.generic").status_code == 201
    operator.close()


def test_nc_061_02_parallel_approvals_respect_daily_limit(octx, monkeypatch):
    ctx = octx
    monkeypatch.setenv("OUTBOUND_DAILY_LIMIT", "3")
    ids = []
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        for i in range(12):
            row = create_approval(c, ctx["a"], UUID(ctx["task"]), "outbound.email", {**PAYLOAD, "to": f"khach{i}@example.com"},
                                  requested_by_type="agent", requested_by=ctx["agent"], ttl_hours=24)
            ids.append(row["id"])
    # One owner session (login is rate-limited), one HTTP client per thread.
    clients = [TestClient(app, base_url="https://testserver", cookies=ctx["owner_client"].cookies) for _ in ids]
    barrier = threading.Barrier(len(ids))
    codes = [None] * len(ids)

    def run(i):
        barrier.wait()
        codes[i] = decide(clients[i], ids[i]).status_code

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(ids))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    for client in clients:
        client.close()
    assert sorted(codes) == [200] * 3 + [409] * 9
    assert len(outbound_rows(ctx)) == 3
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM approvals WHERE organization_id=:o AND status='approved'"), {"o": ctx["a"]}) == 3

