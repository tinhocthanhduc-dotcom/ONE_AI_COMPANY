"""ONE-100: businesses around the shop to call or visit (synthetic data)."""
# ruff: noqa: F811
from datetime import UTC, datetime
from uuid import uuid4

import match_keys
import prospects
import pytest
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import Seed, mctx  # noqa: F401
from test_ledger import as_role

KEY = "k" * 40


@pytest.fixture
def pctx(mctx, monkeypatch):
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", KEY)
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("case_events", "cases", "prospects", "inquiries", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)


ROWS = [
    {"name": "Công ty TNHH Văn phòng Sao Mai", "phone": "0281234567", "tax_code": "0318888001", "address": "12 Lê Lợi",
     "district": "Quận 1", "registered_on": "2026-12-01"},
    {"name": "Công ty CP In Ấn Bến Thành", "phone": "0909111222", "district": "Quận 1", "registered_on": "2026-12-05"},
    {"name": "Kế toán Minh Anh", "phone": "0909333444", "district": "Quận 3"},
]


def load(client, rows=ROWS, kind="new_business"):
    r = client.post("/org/prospects/import", json={"list_kind": kind, "list_name": "DN mới T12", "rows": rows})
    assert r.status_code == 201, r.text
    return r.json()


def open_due(ctx, now=None):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return prospects.open_due(c, ctx["a"], now=now)


def by_name(ctx, name):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM prospects WHERE name=:n"), {"n": name}).mappings().one()


def case_of(ctx, pid):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM cases WHERE process_key='prospect' AND subject_ref=:r"),
                         {"r": str(pid)}).mappings().first()


def test_nc_100_01_import_dedupes_and_rejects(pctx):
    owner = pctx["client"]
    bad = [{"name": "", "phone": "0909000000"}, {"name": "Không liên lạc"}, {"name": "Sai số", "phone": "12"}]
    assert load(owner, ROWS + bad) == {"added": 3, "duplicate": 0, "invalid": 3}
    assert load(owner, [ROWS[1] | {"name": "Trùng SĐT"}, {"name": "Trùng MST", "tax_code": "0318888001"}]) == {
        "added": 0, "duplicate": 2, "invalid": 0}
    listed = owner.get("/org/prospects").json()
    assert listed["counts"] == {"new": 3}
    assert listed["waiting_by_district"][0] == {"district": "Quận 1", "waiting": 2}
    with pctx["admin"].connect() as c:
        meta = c.scalar(text("SELECT metadata::text FROM audit_events WHERE action='prospect.import' LIMIT 1"))
    assert "0909" not in meta and "Sao Mai" not in meta


def test_nc_100_02_daily_cases_by_district_skip_customers(pctx, monkeypatch):
    owner = pctx["client"]
    load(owner)
    with pctx["admin"].begin() as c:  # Kế toán Minh Anh already buys from the shop
        s = Seed(c, pctx["a"], pctx["owner"], synced=datetime.now(UTC))
        s.row("biz_customers", display_name="KT Minh Anh", phone_hash=match_keys.digest("phone", "0909333444", pctx["a"]))
    monkeypatch.setattr(prospects, "PER_DAY", 2)
    assert open_due(pctx) == 2
    assert open_due(pctx) == 0  # today's quota used
    newest = by_name(pctx, "Công ty CP In Ấn Bến Thành")
    assert newest["status"] == "contacting" and case_of(pctx, newest["id"])["assignee_id"] == pctx["owner"]
    assert by_name(pctx, "Kế toán Minh Anh")["status"] in ("customer", "new")
    monkeypatch.setattr(prospects, "PER_DAY", 10)
    open_due(pctx)
    assert by_name(pctx, "Kế toán Minh Anh")["status"] == "customer"
    assert case_of(pctx, by_name(pctx, "Kế toán Minh Anh")["id"]) is None


def test_nc_100_03_interested_becomes_an_answered_inquiry(pctx):
    owner = pctx["client"]
    load(owner)
    open_due(pctx)
    p = by_name(pctx, "Công ty TNHH Văn phòng Sao Mai")
    r = owner.post(f"/org/prospects/{p['id']}/result", json={"result": "interested", "note": "Cần 2 máy in A4"})
    assert r.status_code == 200, r.text
    with pctx["admin"].connect() as c:
        inq = c.execute(text("SELECT * FROM inquiries WHERE id=:id"), {"id": r.json()["inquiry_id"]}).mappings().one()
        inq_case = c.execute(text("SELECT * FROM cases WHERE process_key='inquiry' AND subject_ref=:r"),
                             {"r": str(inq["id"])}).mappings().one()
    assert inq["source"] == "new_business" and inq["phone"] == "0281234567" and inq["tax_code"] == "0318888001"
    assert inq["stage"] == "replied" and inq["first_reply_at"] is not None and inq["need"] == "Cần 2 máy in A4"
    assert inq_case["step_key"] == "follow" and inq_case["assignee_id"] == pctx["owner"]
    done = case_of(pctx, p["id"])
    assert done["status"] == "done" and done["outcome_code"] == "interested"
    assert by_name(pctx, "Công ty TNHH Văn phòng Sao Mai")["status"] == "interested"
    again = owner.post(f"/org/prospects/{p['id']}/result", json={"result": "not_interested", "note": "x"})
    assert again.status_code == 409


def test_nc_100_04_other_results_need_a_reason(pctx):
    owner = pctx["client"]
    load(owner)
    open_due(pctx)
    p = by_name(pctx, "Kế toán Minh Anh")
    assert owner.post(f"/org/prospects/{p['id']}/result", json={"result": "not_interested"}).status_code == 422
    assert owner.post(f"/org/prospects/{p['id']}/result", json={"result": "unreachable", "note": "Gọi 3 lần"}).status_code == 200
    k = case_of(pctx, p["id"])
    assert k["status"] == "done" and k["outcome_code"] == "unreachable"


def test_nc_100_05_staff_see_and_act_only_on_their_own(pctx):
    owner = pctx["client"]
    load(owner)
    with pctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO staff_profiles(id, organization_id, user_id, department, capacity, updated_by)
          VALUES (:id, :a, :u, 'sales', 10, :o)"""), {"id": uuid4(), "a": pctx["a"], "u": pctx["viewer"], "o": pctx["owner"]})
    staff = as_role(pctx, "operator")
    open_due(pctx)
    mine = staff.get("/org/my/prospects").json()["prospects"]
    assert len(mine) == 3 and all(p["phone"] for p in mine) and all(p["case_id"] for p in mine)
    assert staff.get("/org/prospects").status_code == 403
    assert staff.post("/org/prospects/import", json={"list_kind": "other", "rows": ROWS}).status_code == 403
    ok = staff.post(f"/org/prospects/{mine[0]['id']}/result", json={"result": "not_interested", "note": "Đã có nhà cung cấp"})
    assert ok.status_code == 200
    assert staff.post(f"/org/prospects/{uuid4()}/result", json={"result": "unreachable", "note": "x"}).status_code == 404


def test_nc_100_06_other_organization_and_database_guards(pctx):
    owner = pctx["client"]
    load(owner)
    p = by_name(pctx, "Kế toán Minh Anh")
    with pctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET organization_id=:b, role='owner' WHERE id=:id"),
                  {"b": pctx["b"], "id": pctx["member_viewer"]})
    other = sign_in(pctx, "viewer")
    assert other.get("/org/prospects").json()["prospects"] == []
    assert other.post(f"/org/prospects/{p['id']}/result", json={"result": "unreachable", "note": "x"}).status_code == 404
    with pytest.raises(Exception), tenant_transaction(engine(), TenantContext(pctx["a"])) as c:  # noqa: B017
        c.execute(text("DELETE FROM prospects WHERE id=:id"), {"id": p["id"]})
