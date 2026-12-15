"""ONE-098: inquiries of every organization, their source and the five-minute answering case (synthetic data)."""
# ruff: noqa: F811
from datetime import datetime, timedelta
from uuid import uuid4

import cases
import inquiries
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401
from test_ledger import as_role

VN = inquiries.VN


@pytest.fixture
def ictx(context):
    yield context
    with context["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "collection_subjects", "case_events", "cases", "inquiries", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), context)


def sales_staff(ctx):
    """The second user becomes an operator in Sales (gets new inquiry cases)."""
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO staff_profiles(id, organization_id, user_id, department, capacity, updated_by)
          VALUES (:id, :a, :u, 'sales', 10, :o)"""), {"id": uuid4(), "a": ctx["a"], "u": ctx["viewer"], "o": ctx["owner"]})
    return as_role(ctx, "operator")


def add(client, **values):
    body = {"name": "Chị Lan – Văn phòng Phú Mỹ", "phone": "0912 345 678", "source": "zalo", "need": "Máy in A3"}
    r = client.post("/org/inquiries", json=body | values)
    return r


def case_of(ctx, inquiry_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM cases WHERE process_key='inquiry' AND subject_ref=:r"),
                         {"r": str(inquiry_id)}).mappings().first()


def tick(ctx, case_id, **shift):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE cases SET next_check_at = now() - interval '1 minute', version=version+1 WHERE id=:id"),
                  {"id": case_id})
        for column, value in shift.items():
            c.execute(text(f"UPDATE cases SET {column}=:v, version=version+1 WHERE id=:id"), {"v": value, "id": case_id})
    return cases.run_due(engine(), ctx["a"])


def test_nc_098_01_reply_deadline_in_working_hours():
    at = lambda *a: datetime(*a, tzinfo=VN)
    assert inquiries.reply_due(at(2026, 12, 11, 9, 0)) == at(2026, 12, 11, 9, 5)  # Friday morning
    assert inquiries.reply_due(at(2026, 12, 11, 6, 0)) == at(2026, 12, 11, 7, 35)  # before opening
    assert inquiries.reply_due(at(2026, 12, 11, 20, 0)) == at(2026, 12, 12, 7, 35)  # evening -> Saturday
    assert inquiries.reply_due(at(2026, 12, 12, 19, 0)) == at(2026, 12, 14, 7, 35)  # Saturday night -> Monday
    assert inquiries.reply_due(at(2026, 12, 13, 10, 0)) == at(2026, 12, 14, 7, 35)  # Sunday


def test_nc_098_02_phone_and_tax_code():
    assert inquiries.phone("+84 912.345.678") == "0912345678"
    assert inquiries.phone("028 3822 1234") == "02838221234"  # landline
    assert inquiries.phone("") is None and inquiries.tax_code(None) is None
    assert inquiries.tax_code("0312345678-001") == "0312345678-001"
    for bad in ("12345", "0912abc678", "09123456789012"):
        with pytest.raises(inquiries.Invalid):
            inquiries.phone(bad)
    with pytest.raises(inquiries.Invalid):
        inquiries.tax_code("031234567")


def test_nc_098_03_create_opens_a_case_for_sales(ictx):
    staff = sales_staff(ictx)
    r = add(staff)
    assert r.status_code == 201, r.text
    body = r.json()
    row = case_of(ictx, body["id"])
    assert str(row["id"]) == body["case_id"]
    assert row["step_key"] == "reply" and row["department"] == "sales" and row["assignee_id"] == ictx["viewer"]
    assert row["step_due_at"] == datetime.fromisoformat(body["reply_due_at"])
    assert "0912" not in row["title"] and row["title"].startswith("Khách hỏi: Chị Lan")
    with ictx["admin"].connect() as c:
        stored = c.execute(text("SELECT * FROM inquiries WHERE id=:id"), {"id": body["id"]}).mappings().one()
        meta = c.execute(text("""SELECT metadata::text FROM audit_events WHERE action='inquiry.create'
          AND target_id=:id"""), {"id": body["id"]}).scalar()
    assert stored["phone"] == "0912345678" and stored["stage"] == "new" and stored["source"] == "zalo"
    assert "0912345678" not in meta and "Lan" not in meta and "A3" not in meta


def test_nc_098_04_input_rules(ictx):
    owner = sign_in(ictx)
    assert add(owner, phone=None).status_code == 422  # nothing to call back or match
    assert add(owner, phone=None, tax_code="0312345678").status_code == 201
    assert add(owner, phone="12").status_code == 422
    assert add(owner, source="instagram").status_code == 422
    need = add(owner, need="gọi 0987654321 hoặc a@b.vn").json()
    with ictx["admin"].connect() as c:
        text_need = c.scalar(text("SELECT need FROM inquiries WHERE id=:id"), {"id": need["id"]})
    assert "0987654321" not in text_need and "a@b.vn" not in text_need


def test_nc_098_05_without_sales_staff_the_owner_gets_it(ictx):
    owner = sign_in(ictx)
    body = add(owner).json()
    assert case_of(ictx, body["id"])["assignee_id"] == ictx["owner"]


def test_nc_098_06_stage_moves_the_case_and_closes_it(ictx):
    staff = sales_staff(ictx)
    iid = add(staff).json()["id"]
    r = staff.post(f"/org/inquiries/{iid}/stage", json={"stage": "replied"})
    assert r.status_code == 200, r.text
    row = case_of(ictx, iid)
    assert row["step_key"] == "follow" and row["status"] == "open"  # moved at once, not on the next tick
    assert staff.post(f"/org/inquiries/{iid}/stage", json={"stage": "replied"}).status_code == 409  # not backwards
    assert staff.post(f"/org/inquiries/{iid}/stage", json={"stage": "won"}).status_code == 200
    row = case_of(ictx, iid)
    assert row["status"] == "done" and row["outcome_code"] == "won"
    assert staff.post(f"/org/inquiries/{iid}/stage", json={"stage": "lost", "lost_reason": "x"}).status_code == 409
    with ictx["admin"].connect() as c:
        first = c.scalar(text("SELECT first_reply_at FROM inquiries WHERE id=:id"), {"id": iid})
    assert first is not None


def test_nc_098_07_lost_needs_a_reason(ictx):
    owner = sign_in(ictx)
    iid = add(owner).json()["id"]
    assert owner.post(f"/org/inquiries/{iid}/stage", json={"stage": "lost"}).status_code == 422
    assert owner.post(f"/org/inquiries/{iid}/stage", json={"stage": "lost", "lost_reason": "Giá cao"}).status_code == 200
    row = case_of(ictx, iid)
    assert row["status"] == "done" and row["outcome_code"] == "lost"


def test_nc_098_08_staff_only_their_own(ictx):
    owner = sign_in(ictx)
    mine_not = add(owner).json()["id"]  # assigned to the owner (no sales staff yet)
    staff = sales_staff(ictx)
    mine = add(staff).json()["id"]
    assert staff.get("/org/inquiries").status_code == 403  # list with phones: admin+
    listed = staff.get("/org/my/inquiries").json()["inquiries"]
    assert [i["id"] for i in listed] == [mine] and listed[0]["phone"] == "0912345678"
    assert staff.post(f"/org/inquiries/{mine_not}/stage", json={"stage": "replied"}).status_code == 404
    assert staff.post(f"/org/inquiries/{uuid4()}/stage", json={"stage": "replied"}).status_code == 404
    viewer = as_role(ictx, "viewer")
    assert viewer.post("/org/inquiries", json={"name": "x", "phone": "0912345678", "source": "zalo"}).status_code == 403


def test_nc_098_09_other_organization_cannot_see(ictx):
    owner = sign_in(ictx)
    iid = add(owner).json()["id"]
    with ictx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET organization_id=:b WHERE id=:id"), {"b": ictx["b"], "id": ictx["member_viewer"]})
        c.execute(text("UPDATE memberships SET role='owner' WHERE id=:id"), {"id": ictx["member_viewer"]})
    other = sign_in(ictx, "viewer")
    assert other.get("/org/inquiries").json()["inquiries"] == []
    assert other.post(f"/org/inquiries/{iid}/stage", json={"stage": "replied"}).status_code == 404


def test_nc_098_10_overdue_escalates_every_ten_minutes(ictx):
    owner = sign_in(ictx)
    iid = add(owner).json()["id"]
    row = case_of(ictx, iid)
    assert tick(ictx, row["id"], step_due_at=datetime.now(VN) - timedelta(minutes=1)) == ["reminder"]
    after = case_of(ictx, iid)
    assert after["escalation"] == 1
    # Ten minutes later, moved to working hours (ONE-113: the old fixed 10-minute check failed after 17:50 VN).
    expected = inquiries.escalation_due(datetime.now(VN))
    assert timedelta(0) <= expected - after["step_due_at"] < timedelta(minutes=2)  # not the default 24 hours


def test_nc_098_11_tick_follows_a_stage_set_elsewhere(ictx):
    owner = sign_in(ictx)
    iid = add(owner).json()["id"]
    row = case_of(ictx, iid)
    with ictx["admin"].begin() as c:  # e.g. an admin page that does not move the case
        c.execute(text("""UPDATE inquiries SET stage='quoted', first_reply_at=now(), version=version+1 WHERE id=:id"""),
                  {"id": iid})
    tick(ictx, row["id"])
    assert case_of(ictx, iid)["step_key"] == "follow"


def test_nc_098_12_staff_cannot_close_reply_with_a_click(ictx):
    staff = sales_staff(ictx)
    iid = add(staff).json()["id"]
    case_id = case_of(ictx, iid)["id"]
    r = staff.post(f"/org/my/cases/{case_id}/done", json={})
    assert r.status_code == 409 and r.json()["detail"] == "form"  # answered = stage on the inquiry


def test_nc_098_13_summary_by_source(ictx):
    owner = sign_in(ictx)
    on_time = add(owner, source="zalo").json()["id"]
    late = add(owner, source="zalo").json()["id"]
    add(owner, source="google_maps")
    owner.post(f"/org/inquiries/{on_time}/stage", json={"stage": "won"})
    day = datetime.now(VN).date() - timedelta(days=1)
    while day.weekday() > 4:  # a weekday in the last week, 09:00, answered at 09:30
        day -= timedelta(days=1)
    received = datetime(day.year, day.month, day.day, 9, 0, tzinfo=VN)
    with ictx["admin"].begin() as c:
        c.execute(text("""UPDATE inquiries SET received_at=:r, first_reply_at=:f, stage='replied', version=version+1
          WHERE id=:id"""), {"r": received, "f": received + timedelta(minutes=30), "id": late})
    data = owner.get("/org/inquiries").json()
    zalo = next(s for s in data["summary"]["sources"] if s["source"] == "zalo")
    assert zalo["received"] == 2 and zalo["replied"] == 2 and zalo["on_time"] == 1 and zalo["won"] == 1
    assert zalo["on_time_percent"] == 50
    maps = next(s for s in data["summary"]["sources"] if s["source"] == "google_maps")
    assert maps["received"] == 1 and maps["replied"] == 0 and maps["median_reply_minutes"] is None
    assert data["summary"]["total"]["received"] == 3
    assert len(data["inquiries"]) == 3 and all("reply_due_at" in i for i in data["inquiries"])


def test_nc_098_14_database_guards(ictx):
    owner = sign_in(ictx)
    iid = add(owner).json()["id"]
    with ictx["admin"].begin() as c:
        c.execute(text("UPDATE inquiries SET stage='won', first_reply_at=now(), version=version+1 WHERE id=:id"),
                  {"id": iid})
    for sql in ("UPDATE inquiries SET stage='quoted', version=version+1 WHERE id=:id",
                "UPDATE inquiries SET first_reply_at=now() - interval '1 day', version=version+1 WHERE id=:id",
                "DELETE FROM inquiries WHERE id=:id"):
        # As the application role (forbid_mutation lets a superuser through).
        with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(ictx["a"])) as c:
            c.execute(text(sql), {"id": iid})


def test_nc_098_15_stored_name_is_masked(ictx):
    """Review #220 L1: the name keeps no phone number or e-mail address (it reaches staff and case titles)."""
    owner = sign_in(ictx)
    iid = add(owner, name="Anh Minh 0912345678 minh@example.invalid").json()["id"]
    with ictx["admin"].connect() as c:
        name = c.scalar(text("SELECT name FROM inquiries WHERE id=:id"), {"id": iid})
    assert name.startswith("Anh Minh") and "0912345678" not in name and "minh@example.invalid" not in name


def test_nc_098_16_straight_to_lost_is_not_an_answer(ictx):
    """Review #220 I1: "new" -> "lost" without anyone answering is not counted as answered (on time or not)."""
    owner = sign_in(ictx)
    lost = add(owner).json()["id"]
    answered = add(owner).json()["id"]
    assert owner.post(f"/org/inquiries/{lost}/stage", json={"stage": "lost", "lost_reason": "Gọi nhầm số"}).status_code == 200
    assert owner.post(f"/org/inquiries/{answered}/stage", json={"stage": "replied"}).status_code == 200
    assert owner.post(f"/org/inquiries/{answered}/stage", json={"stage": "lost", "lost_reason": "Chê giá"}).status_code == 200
    zalo = owner.get("/org/inquiries").json()["summary"]["sources"][0]
    assert zalo["received"] == 2 and zalo["replied"] == 1 and zalo["on_time"] == 1 and zalo["lost"] == 2


def test_nc_098_17_escalation_stays_in_working_hours():
    """Review #220 I2: an inquiry overdue near closing time escalates at the next opening, not at night."""
    at = lambda *a: datetime(*a, tzinfo=VN)
    assert inquiries.escalation_due(at(2026, 12, 11, 10, 0)) == at(2026, 12, 11, 10, 10)
    assert inquiries.escalation_due(at(2026, 12, 11, 17, 55)) == at(2026, 12, 12, 7, 30)
    assert inquiries.escalation_due(at(2026, 12, 12, 17, 58)) == at(2026, 12, 14, 7, 30)  # Saturday -> Monday
