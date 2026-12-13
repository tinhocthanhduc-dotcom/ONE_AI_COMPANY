"""ONE-081 (ADR-0007 C03 PR1): staff profiles, "Việc của tôi", hand-over steps, auto-assign, staff KPIs, staff CLI."""
import os
from uuid import uuid4

import cases
import kpis
import processes
import pytest
import staff_cli
from main import engine
from sqlalchemy import create_engine, text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_ledger import as_role

MONTH = kpis.today_in("Asia/Ho_Chi_Minh").isoformat()[:7]


@pytest.fixture
def sctx(context):  # noqa: F811
    yield context
    with context["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "collection_subjects", "case_events", "cases", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), context)


def create(client, **extra):
    body = {"process": "manual", "title": "Giao mực cho khách", "department": "operations"} | extra
    r = client.post("/org/cases", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def case_row(ctx, case_id):
    with ctx["admin"].connect() as c:
        return dict(c.execute(text("SELECT * FROM cases WHERE id=:id"), {"id": case_id}).mappings().one())


def kinds(ctx, case_id):
    with ctx["admin"].connect() as c:
        return [r.kind for r in c.execute(text("SELECT kind FROM case_events WHERE case_id=:id ORDER BY created_at, id"),
                                          {"id": case_id})]


def test_nc_081_01_my_cases_flow_and_hand_over(sctx):
    staff = as_role(sctx, "operator")  # the second user, now an operator; signs them in
    sign_in(sctx)
    mine = create(sctx["client"], assignee={"type": "user", "id": str(sctx["viewer"])})["id"]
    other = create(sctx["client"], assignee={"type": "user", "id": str(sctx["owner"])})["id"]
    sign_in(sctx, "viewer")
    assert staff.get("/org/cases").status_code == 403  # the admin list stays admin+
    body = staff.get("/org/my/cases").json()
    assert [c["id"] for c in body["cases"]] == [mine] and body["counts"] == {"open": 1, "new": 1, "overdue": 0}
    assert staff.get(f"/org/my/cases/{other}").status_code == 404
    assert staff.post(f"/org/my/cases/{other}/accept", json={}).status_code == 404
    assert staff.post(f"/org/my/cases/{mine}/accept", json={}).status_code == 200
    assert staff.post(f"/org/my/cases/{mine}/accept", json={}).status_code == 409
    assert staff.post(f"/org/my/cases/{mine}/start", json={"amount_minor": 5}).status_code == 422
    assert staff.post(f"/org/my/cases/{mine}/start", json={}).status_code == 200
    detail = staff.get(f"/org/my/cases/{mine}").json()["case"]
    assert detail["accepted"] and detail["started"]
    r = staff.post(f"/org/my/cases/{mine}/done", json={"note": "Đã giao, khách gọi 0912345678", "amount_minor": 450_000})
    assert r.status_code == 200 and r.json()["masked_values"] == 1
    row = case_row(sctx, mine)
    # Acceptance goes to the person who gave the case.
    assert row["step_key"] == "check" and (row["assignee_type"], row["assignee_id"]) == ("user", sctx["owner"])
    assert staff.get("/org/my/cases").json()["counts"]["open"] == 0
    sign_in(sctx)
    assert sctx["client"].post(f"/org/cases/{mine}/advance", json={"to_step": "do", "note": "Thiếu biên nhận"}).status_code == 200
    row = case_row(sctx, mine)
    # Rework goes back to the person who did it.
    assert row["step_key"] == "do" and row["assignee_id"] == sctx["viewer"]
    assert kinds(sctx, mine) == ["created", "accept", "start", "step", "step"]
    with sctx["admin"].connect() as c:
        ev = c.execute(text("""SELECT amount_minor, due_at, note FROM case_events WHERE case_id=:id AND kind='step'
          ORDER BY created_at LIMIT 1"""), {"id": mine}).one()
    assert ev.amount_minor == 450_000 and ev.due_at is not None and "0912345678" not in ev.note


def test_nc_081_02_decline_needs_reason_and_unassigns(sctx):
    staff = as_role(sctx, "operator")
    sign_in(sctx)
    case_id = create(sctx["client"], assignee={"type": "user", "id": str(sctx["viewer"])})["id"]
    sign_in(sctx, "viewer")
    assert staff.post(f"/org/my/cases/{case_id}/decline", json={"note": "  "}).status_code == 422
    assert staff.post(f"/org/my/cases/{case_id}/decline", json={"note": "Không có xe"}).status_code == 200
    row = case_row(sctx, case_id)
    assert row["assignee_id"] is None and row["status"] == "open"
    assert staff.get("/org/my/cases").json()["cases"] == []
    assert staff.post(f"/org/my/cases/{case_id}/done", json={}).status_code == 404


def test_nc_081_03_profiles_and_auto_assign_by_load(sctx):
    owner = sign_in(sctx)
    as_role(sctx, "operator")
    sign_in(sctx)
    r = owner.post(f"/org/staff/{sctx['viewer']}", json={"department": "operations", "skills": [" Giao hàng ", "giao hàng", "Sửa máy in"], "capacity": 1})
    assert r.status_code == 200 and r.json()["skills"] == ["Giao hàng", "Sửa máy in"]
    assert owner.post(f"/org/staff/{uuid4()}", json={"department": "sales"}).status_code == 404
    assert owner.post(f"/org/staff/{sctx['viewer']}", json={"department": "owner"}).status_code == 422
    assert owner.post(f"/org/staff/{sctx['viewer']}", json={"department": "sales", "skills": ["x" * 41]}).status_code == 422
    listing = owner.get("/org/staff").json()
    person = next(p for p in listing["staff"] if p["user_id"] == str(sctx["viewer"]))
    # ONE-106: the owner sees sign-in e-mails; an admin never does (checked below).
    assert person["department"] == "operations" and person["capacity"] == 1 and person["email"] == sctx["email_viewer"]
    first = create(owner, auto_assign=True)
    assert first["assigned"] and case_row(sctx, first["id"])["assignee_id"] == sctx["viewer"]
    second = create(owner, auto_assign=True)  # capacity 1 reached
    assert not second["assigned"] and case_row(sctx, second["id"])["assignee_id"] is None
    assert not create(owner, auto_assign=True, department="sales")["assigned"]  # nobody in sales
    with sctx["admin"].begin() as c:  # a second owner -> admin, to read the list as an admin
        c.execute(text("UPDATE memberships SET role='admin' WHERE id=:id"), {"id": sctx["member_owner"]})
    as_admin = owner.get("/org/staff")  # review #235 L2: an admin gets the list (200), without any e-mail
    assert as_admin.status_code == 200 and as_admin.json()["staff"]
    assert all("email" not in p for p in as_admin.json()["staff"]) and "@" not in as_admin.text
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='owner' WHERE id=:id"), {"id": sctx["member_owner"]})
    staff = as_role(sctx, "operator")
    assert staff.post(f"/org/staff/{sctx['viewer']}", json={"department": "sales"}).status_code == 403
    assert staff.get("/org/staff").status_code == 403


def test_nc_081_04_staff_kpi_owner_only(sctx):
    staff = as_role(sctx, "operator")
    sign_in(sctx)
    case_id = create(sctx["client"], assignee={"type": "user", "id": str(sctx["viewer"])})["id"]
    sign_in(sctx, "viewer")
    assert staff.post(f"/org/my/cases/{case_id}/done", json={"amount_minor": 300_000}).status_code == 200
    assert staff.get(f"/org/staff/kpi/{MONTH}").status_code == 403
    admin = as_role(sctx, "admin")
    assert admin.get(f"/org/staff/kpi/{MONTH}").status_code == 403
    owner = sign_in(sctx)
    assert owner.get("/org/staff/kpi/2026-13").status_code == 422
    rows = owner.get(f"/org/staff/kpi/{MONTH}").json()["staff"]
    me = next(r for r in rows if r["user_id"] == str(sctx["viewer"]))
    # ONE-111 (review #240 I1): the money counts only once the person who gave the work accepts it.
    assert (me["finished"], me["on_time"], me["on_time_percent"], me["collected_minor"]) == (1, 1, 100, 0)
    r = owner.post(f"/org/cases/{case_id}/advance", json={"to_step": "done", "outcome": "completed"})
    assert r.status_code == 200, r.text
    rows = owner.get(f"/org/staff/kpi/{MONTH}").json()["staff"]
    assert next(r for r in rows if r["user_id"] == str(sctx["viewer"]))["collected_minor"] == 300_000
    assert next(r for r in rows if r["user_id"] == str(sctx["owner"]))["collected_minor"] == 0



def test_nc_112_02_manual_money_once_and_only_when_accepted(sctx):
    """Review #241: work sent back and done again counts its last amount once (L1); work closed other than
    "completed" counts nothing (L2)."""
    staff = as_role(sctx, "operator")
    owner = sign_in(sctx)
    first = create(owner, assignee={"type": "user", "id": str(sctx["viewer"])})["id"]
    second = create(owner, assignee={"type": "user", "id": str(sctx["viewer"])})["id"]
    staff = sign_in(sctx, "viewer")
    assert staff.post(f"/org/my/cases/{first}/done", json={"amount_minor": 5_000_000}).status_code == 200
    owner = sign_in(sctx)
    assert owner.post(f"/org/cases/{first}/advance", json={"to_step": "do", "note": "thiếu biên nhận"}).status_code == 200
    staff = sign_in(sctx, "viewer")
    assert staff.post(f"/org/my/cases/{first}/done", json={"amount_minor": 4_000_000}).status_code == 200
    assert staff.post(f"/org/my/cases/{second}/done", json={"amount_minor": 9_000_000}).status_code == 200
    owner = sign_in(sctx)
    assert owner.post(f"/org/cases/{first}/advance", json={"to_step": "done", "outcome": "completed"}).status_code == 200
    assert owner.post(f"/org/cases/{second}/advance", json={"to_step": "done", "outcome": "failed"}).status_code == 200
    rows = owner.get(f"/org/staff/kpi/{MONTH}").json()["staff"]
    assert next(r for r in rows if r["user_id"] == str(sctx["viewer"]))["collected_minor"] == 4_000_000

def test_nc_081_05_staff_cli_adds_account_once(sctx, monkeypatch):
    admin = create_engine(os.environ["TEST_ADMIN_DATABASE_URL"])
    with admin.begin() as c:
        slug = c.scalar(text("SELECT slug FROM organizations WHERE id=:a"), sctx)
    email = f"nv-{uuid4().hex[:8]}@example.invalid"
    try:
        out = staff_cli.add(admin, slug=slug, email=email, name=" Nhân  viên ", department="service",
                            password="synthetic-password-123")
        with admin.connect() as c:
            m = c.execute(text("""SELECT m.role, m.status, u.display_name, s.department FROM memberships m
              JOIN users u ON u.id = m.user_id LEFT JOIN staff_profiles s ON s.user_id = m.user_id
              WHERE m.user_id = :u"""), {"u": out["user_id"]}).one()
            assert c.scalar(text("SELECT count(*) FROM audit_events WHERE action='staff.account_add' AND target_id=:u"),
                            {"u": out["user_id"]}) == 1
        assert tuple(m) == ("operator", "active", "Nhân viên", "service")
        for bad in ({"email": email}, {"department": "owner"}, {"role": "owner"}, {"slug": "khong-co-to-chuc"},
                    {"password": "ngan"}):
            args = {"slug": slug, "email": f"x-{uuid4().hex[:8]}@example.invalid", "name": "B",
                    "password": "synthetic-password-123"} | bad
            with pytest.raises(staff_cli.StaffCliError):
                staff_cli.add(admin, **args)
        monkeypatch.setenv("BOOTSTRAP_DATABASE_URL", "postgresql+psycopg://unused@127.0.0.1:1/x")
        assert staff_cli.main(["add", "--org-slug", slug, "--email", "sai", "--name", "B"], ask=lambda _: "") == 2
    finally:
        with admin.begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            ids = [r.id for r in c.execute(text("SELECT id FROM users WHERE email LIKE '%@example.invalid' AND (email=:e OR email LIKE 'x-%')"), {"e": email})]
            for table, col in (("audit_events", "target_id"), ("staff_profiles", "user_id"), ("memberships", "user_id"),
                               ("user_credentials", "user_id"), ("users", "id")):
                c.execute(text(f"DELETE FROM {table} WHERE {col} = ANY(:ids)"), {"ids": ids})
        admin.dispose()


def test_step_assign_to_is_checked():
    with pytest.raises(ValueError):
        processes.Step("x", "x", None, "person", None, (processes.DONE,), assign_to="boss")
    assert processes.MANUAL.step("check").assign_to == "creator" and processes.MANUAL.step("do").assign_to == "last_actor"


def test_nc_081_06_suspended_staff_skipped_and_hand_over_falls_back(sctx):
    """Review #188 L1: a suspended member is not auto-assigned; hand-over to a suspended creator keeps the doer."""
    owner = sign_in(sctx)
    as_role(sctx, "operator")
    owner = sign_in(sctx)
    assert owner.post(f"/org/staff/{sctx['viewer']}", json={"department": "operations"}).status_code == 200
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET status='suspended' WHERE id=:m"), {"m": sctx["member_viewer"]})
    assert not create(owner, auto_assign=True)["assigned"]
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET status='active' WHERE id=:m"), {"m": sctx["member_viewer"]})
    case_id = create(owner, assignee={"type": "user", "id": str(sctx["viewer"])})["id"]
    # The creator (owner) leaves before acceptance: the case stays with the person who did it.
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET status='suspended' WHERE id=:m"), {"m": sctx["member_owner"]})
    try:
        with tenant_transaction(engine(), TenantContext(sctx["a"])) as c:
            row = cases.lock(c, case_id)
            cases.staff_action(c, sctx["a"], row, "done", user_id=sctx["viewer"])
        row = case_row(sctx, case_id)
        assert row["step_key"] == "check" and row["assignee_id"] == sctx["viewer"]
    finally:
        with sctx["admin"].begin() as c:
            c.execute(text("UPDATE memberships SET status='active' WHERE id=:m"), {"m": sctx["member_owner"]})


def test_nc_081_07_staff_cli_needs_bootstrap_role(sctx):
    """Review #188 L1: the app role (RLS, no bypass) is refused before anything is written."""
    app_engine = create_engine(os.environ["DATABASE_URL"])
    try:
        with pytest.raises(staff_cli.StaffCliError, match="bootstrap"):
            staff_cli.add(app_engine, slug="khong-quan-trong", email="nv@example.invalid", name="B",
                          password="synthetic-password-123")
    finally:
        app_engine.dispose()
