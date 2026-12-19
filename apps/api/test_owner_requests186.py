"""ONE-186 (CC2): the owner's requests to departments, split into Việc, accepted or sent back."""
from datetime import timedelta

import kpis
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_ledger import as_role

TODAY = kpis.today_in("Asia/Ho_Chi_Minh")


@pytest.fixture
def rctx(context):  # noqa: F811
    yield context
    with context["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("request_items", "owner_requests", "case_events", "cases", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), context)


def body(**extra):
    return {"title": "Tăng doanh thu dịch vụ máy in tháng tới", "result": "Kế hoạch có số, gọi 0912345678",
            "due_on": (TODAY + timedelta(days=7)).isoformat(),
            "items": [{"department": "sales", "title": "Tìm khách tiềm năng"},
                      {"department": "marketing", "title": "Lên chiến dịch tiếp cận"},
                      {"department": "finance", "title": "Tính chi phí và lợi nhuận"}]} | extra


def close(ctx, case_ids):
    """Close the given cases as done (the department did the work, the owner accepted it)."""
    with ctx["admin"].begin() as c:
        c.execute(text("""UPDATE cases SET status='done', step_due_at=NULL, next_check_at=NULL, closed_at=now(),
            version=version+1 WHERE id = ANY(:ids)"""), {"ids": case_ids})


def test_nc_186_01_create_splits_into_cases_and_progress(rctx):
    with rctx["admin"].begin() as c:  # a sales staff member: the sales item goes to him
        c.execute(text("""INSERT INTO staff_profiles(id, organization_id, user_id, department, capacity, updated_by)
          VALUES (gen_random_uuid(), :a, :owner, 'sales', 10, :owner)"""), rctx)
    client = sign_in(rctx)
    r = client.post("/org/requests", json=body())
    assert r.status_code == 201, r.text
    rid, ids = r.json()["id"], r.json()["cases"]
    assert len(ids) == 3 and r.json()["masked_values"] == 1
    with rctx["admin"].connect() as c:
        rows = c.execute(text("""SELECT department, process_key, step_key, assignee_id, created_by, due_at
          FROM cases WHERE id = ANY(:ids) ORDER BY department"""), {"ids": ids}).mappings().all()
        stored = c.execute(text("SELECT result FROM owner_requests WHERE id=:id"), {"id": rid}).scalar()
    assert [x["department"] for x in rows] == ["finance", "marketing", "sales"]
    assert all(x["process_key"] == "manual" and x["step_key"] == "do" and x["created_by"] == rctx["owner"] for x in rows)
    assert rows[2]["assignee_id"] == rctx["owner"] and rows[0]["assignee_id"] is None  # sales staff; finance: nobody
    assert "0912345678" not in stored
    detail = client.get(f"/org/requests/{rid}").json()
    assert detail["request"]["stage"] == "running" and detail["request"]["items"] == 3
    assert detail["request"]["percent"] == 0 and len(detail["cases"]) == 3
    close(rctx, ids[:2])
    listing = client.get("/org/requests").json()["requests"]
    assert listing[0]["id"] == rid and listing[0]["items_done"] == 2 and listing[0]["percent"] == 66


def test_nc_186_02_accept_only_when_all_closed(rctx):
    client = sign_in(rctx)
    r = client.post("/org/requests", json=body())
    rid, ids = r.json()["id"], r.json()["cases"]
    assert client.post(f"/org/requests/{rid}/decide", json={"verdict": "accept"}).status_code == 409
    close(rctx, ids)
    cc = client.get("/org/command-center").json()["requests_review"]
    assert cc["total"] == 1 and cc["items"][0]["id"] == rid
    assert client.get(f"/org/requests/{rid}").json()["request"]["stage"] == "review"
    ok = client.post(f"/org/requests/{rid}/decide", json={"verdict": "accept", "note": "Tốt"})
    assert ok.status_code == 200, ok.text
    assert client.get(f"/org/requests/{rid}").json()["request"]["stage"] == "accepted"
    assert client.post(f"/org/requests/{rid}/decide", json={"verdict": "cancel"}).status_code == 409
    assert client.post(f"/org/requests/{rid}/items", json={"items": [{"department": "sales", "title": "x"}]}).status_code == 409
    with rctx["admin"].connect() as c:
        actions = [a for (a,) in c.execute(text("SELECT action FROM audit_events WHERE target_id=:id ORDER BY created_at"),
                                           {"id": rid})]
    assert actions == ["request.create", "request.accept"]


def test_nc_186_03_redo_adds_a_round_and_cancel_closes_open_cases(rctx):
    client = sign_in(rctx)
    r = client.post("/org/requests", json=body())
    rid, ids = r.json()["id"], r.json()["cases"]
    close(rctx, ids)
    assert client.post(f"/org/requests/{rid}/decide", json={"verdict": "redo", "note": "Thiếu số"}).status_code == 422
    assert client.post(f"/org/requests/{rid}/decide", json={"verdict": "redo", "items": [
        {"department": "sales", "title": "Bổ sung số liệu"}]}).status_code == 422  # a note says what is missing
    redo = client.post(f"/org/requests/{rid}/decide", json={"verdict": "redo", "note": "Thiếu số liệu khách cũ",
                                                            "items": [{"department": "sales", "title": "Bổ sung số liệu"}]})
    assert redo.status_code == 200, redo.text
    detail = client.get(f"/org/requests/{rid}").json()
    assert detail["request"]["rounds"] == 2 and detail["request"]["stage"] == "running"
    assert [c["round"] for c in detail["cases"]] == [1, 1, 1, 2]
    cancel = client.post(f"/org/requests/{rid}/decide", json={"verdict": "cancel", "note": "Không cần nữa"})
    assert cancel.status_code == 200, cancel.text
    with rctx["admin"].connect() as c:
        status = c.execute(text("SELECT status FROM cases WHERE id=:id"), {"id": redo.json()["cases"][0]}).scalar()
    assert status == "cancelled"
    assert client.get(f"/org/requests/{rid}").json()["request"]["stage"] == "cancelled"


def test_nc_186_04_input_checks(rctx):
    client = sign_in(rctx)
    assert client.post("/org/requests", json=body(due_on=(TODAY - timedelta(days=1)).isoformat())).status_code == 422
    assert client.post("/org/requests", json=body(due_on=(TODAY + timedelta(days=400)).isoformat())).status_code == 422
    assert client.post("/org/requests", json=body(items=[])).status_code == 422
    assert client.post("/org/requests", json=body(items=[{"department": "nope", "title": "x"}])).status_code == 422
    assert client.post("/org/requests", json=body(items=[{"department": "sales", "title": "x"}] * 11)).status_code == 422
    assert client.post("/org/requests", json=body(extra=1)).status_code == 422
    assert client.get("/org/requests/00000000-0000-4000-8000-000000000000").status_code == 404


def test_nc_186_05_admin_only_and_tenant(rctx):
    rid = sign_in(rctx).post("/org/requests", json=body()).json()["id"]
    operator = as_role(rctx, "operator")
    assert operator.get("/org/requests").status_code == 403
    assert operator.post("/org/requests", json=body()).status_code == 403
    assert operator.post(f"/org/requests/{rid}/decide", json={"verdict": "cancel"}).status_code == 403
    with tenant_transaction(engine(), TenantContext(rctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM owner_requests")) == 0
        assert c.scalar(text("SELECT count(*) FROM request_items")) == 0


def test_nc_186_06_decided_final_items_append_only(rctx):
    client = sign_in(rctx)
    r = client.post("/org/requests", json=body())
    rid = r.json()["id"]
    client.post(f"/org/requests/{rid}/decide", json={"verdict": "cancel"})
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(rctx["a"])) as c:
        c.execute(text("UPDATE owner_requests SET status='open', decided_at=NULL WHERE id=:id"), {"id": rid})
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(rctx["a"])) as c:
        c.execute(text("DELETE FROM request_items WHERE request_id=:id"), {"id": rid})
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(rctx["a"])) as c:
        c.execute(text("UPDATE owner_requests SET title='x' WHERE id=:id"), {"id": rid})


def test_nc_186_07_nothing_done_cannot_be_accepted(rctx):
    """Review #391 L1: all Việc cancelled, none done -> 409, the request stays open."""
    client = sign_in(rctx)
    r = client.post("/org/requests", json=body(items=[{"department": "sales", "title": "Gọi khách"}]))
    rid, ids = r.json()["id"], r.json()["cases"]
    with rctx["admin"].begin() as c:
        c.execute(text("""UPDATE cases SET status='cancelled', step_due_at=NULL, next_check_at=NULL, closed_at=now(),
            version=version+1 WHERE id = ANY(:ids)"""), {"ids": ids})
    refused = client.post(f"/org/requests/{rid}/decide", json={"verdict": "accept"})
    assert refused.status_code == 409 and refused.json()["detail"] == "nothing_done"
    assert client.get(f"/org/requests/{rid}").json()["request"]["status"] == "open"
