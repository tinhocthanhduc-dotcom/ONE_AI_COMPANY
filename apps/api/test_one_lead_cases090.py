"""ONE-090: one case per lead of ONE, following the lead's stage (synthetic data, isolated PostgreSQL)."""
# ruff: noqa: F811
import cases
import one_lead_cases
import pytest
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401
from test_ledger import lctx  # noqa: F401
from test_one_leads057 import octx  # noqa: F401


@pytest.fixture
def kctx(octx):
    yield octx
    with octx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "collection_subjects", "case_events", "cases"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), octx)


def lead(client, name="Tiệm in Bình Minh", contact="binhminh@example.invalid"):
    r = client.post("/org/one-leads", json={"business_name": name, "contact": contact, "source": "referral"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def open_new(ctx):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return one_lead_cases.open_new(c, ctx["a"])


def case(ctx, lead_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM cases WHERE process_key='one_lead' AND subject_ref=:r"),
                         {"r": str(lead_id)}).mappings().first()


def tick(ctx, case_id):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE cases SET next_check_at = now() - interval '1 minute', version=version+1 WHERE id=:id"),
                  {"id": case_id})
    return cases.run_due(engine(), ctx["a"])


def test_nc_090_01_one_case_per_open_lead(kctx):
    owner = sign_in(kctx)
    new = lead(owner)
    later = lead(owner, "Công ty Văn phòng Xanh", "xanh@example.invalid")
    assert owner.post(f"/org/one-leads/{later}/stage", json={"stage": "qualified"}).status_code == 200
    lost = lead(owner, "Shop Đã Bỏ", "bo@example.invalid")
    assert owner.post(f"/org/one-leads/{lost}/stage", json={"stage": "lost", "lost_reason": "Chưa cần"}).status_code == 200
    assert open_new(kctx) == 2
    assert open_new(kctx) == 0  # idempotent
    row = case(kctx, new)
    assert row["step_key"] == "reply" and row["department"] == "sales" and row["assignee_id"] == kctx["owner"]
    assert row["title"] == "Lead Tiệm in Bình Minh" and "@" not in row["title"]
    assert case(kctx, later)["step_key"] == "proposal"  # starts on the step of its stage
    assert case(kctx, lost) is None


def test_nc_090_02_case_follows_the_stage_and_closes(kctx):
    owner = sign_in(kctx)
    lid = lead(owner)
    open_new(kctx)
    row = case(kctx, lid)
    tick(kctx, row["id"])
    assert case(kctx, lid)["step_key"] == "reply"  # stage unchanged: stays
    assert owner.post(f"/org/one-leads/{lid}/stage", json={"stage": "contacted"}).status_code == 200
    tick(kctx, row["id"])
    assert case(kctx, lid)["step_key"] == "demo"
    assert owner.post(f"/org/one-leads/{lid}/stage", json={"stage": "proposal"}).status_code == 200
    tick(kctx, row["id"])
    assert case(kctx, lid)["step_key"] == "decide"
    assert owner.post(f"/org/one-leads/{lid}/stage", json={"stage": "won"}).status_code == 200
    tick(kctx, row["id"])
    done = case(kctx, lid)
    assert done["status"] == "done" and done["outcome_code"] == "won"
    assert open_new(kctx) == 0  # never reopened


def test_nc_090_03_lost_and_erased_close_the_case(kctx):
    owner = sign_in(kctx)
    lost = lead(owner)
    erased = lead(owner, "Cửa hàng Xóa", "xoa@example.invalid")
    open_new(kctx)
    assert owner.post(f"/org/one-leads/{lost}/stage", json={"stage": "lost", "lost_reason": "Giá cao"}).status_code == 200
    assert owner.post(f"/org/one-leads/{erased}/erase").status_code == 200
    for lid, outcome in ((lost, "lost"), (erased, "not_needed")):
        tick(kctx, case(kctx, lid)["id"])
        row = case(kctx, lid)
        assert row["status"] == "done" and row["outcome_code"] == outcome, lid


def test_nc_090_04_title_masks_contacts_and_only_in_the_one_organization(kctx, monkeypatch):
    owner = sign_in(kctx)
    lid = lead(owner, "Anh Minh 0912345678 minh@example.invalid", "minh2@example.invalid")
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(kctx["b"]))
    assert open_new(kctx) == 0 and case(kctx, lid) is None
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(kctx["a"]))
    assert open_new(kctx) == 1
    title = case(kctx, lid)["title"]
    assert "Anh Minh" in title and "0912345678" not in title and "minh@example.invalid" not in title


def test_nc_090_05_one_case_per_lead_ever(kctx):
    """A case cancelled by the owner is not reopened while the lead stays open."""
    owner = sign_in(kctx)
    lid = lead(owner)
    open_new(kctx)
    assert owner.post(f"/org/cases/{case(kctx, lid)['id']}/cancel", json={"note": "trùng lead"}).status_code == 200
    assert open_new(kctx) == 0
