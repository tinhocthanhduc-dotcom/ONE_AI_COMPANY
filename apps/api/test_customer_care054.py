"""ONE-054 Customer Care agent, support inbox and answer templates: fake provider, isolated PostgreSQL."""
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import customer_care_agent as cc
import pytest
import scheduler
import support
import test_finance_agent as tf
from main import engine
from model_gateway import FakeProviderModel
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import sign_in
from test_ledger import as_role

budget_context = tf.budget_context
context = tf.context
model_ctx = tf.model_ctx
SECRET_NAME = "Chị Lan Bí Mật"
ANSWER = "Cửa hàng mở cửa 8h–20h, số 15 Đường Số 1, ĐT 028 1234 5678."


@pytest.fixture
def cctx(model_ctx):
    ctx = model_ctx
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET role_key='customer_care' WHERE id=:id"), {"id": ctx["agent"]})
    tf.set_input(ctx, {"max_tickets": 10})
    yield ctx
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("agent_reports", "support_tickets", "support_templates", "approvals"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), ctx)


def allow_messages(ctx):
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO policy_versions(id,organization_id,version,document,created_by)
          VALUES (:id,:org,2,CAST(:doc AS jsonb),:user)"""),
          {"id": uuid4(), "org": ctx["a"], "user": ctx["owner"], "doc": json.dumps({"model_allowed_r_fields": ["support_message"]})})


def ticket(client, **extra):
    body = {"channel": "zalo", "customer_label": SECRET_NAME,
            "message": "Cho hỏi cửa hàng mở cửa mấy giờ? Gọi em 0912345678 hoặc lan@example.com"} | extra
    return client.post("/org/support/tickets", json=body)


def template(client, **extra):
    return client.post("/org/support/templates", json={"topic": "Giờ mở cửa", "question": "Cửa hàng mở cửa mấy giờ?",
                                                       "answer": ANSWER} | extra)


def capture(monkeypatch, response):
    models = []

    def factory(**default):
        default["response"] = response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)
        model = FakeProviderModel(**default)
        models.append(model)
        return model

    monkeypatch.setattr(cc, "FakeProviderModel", factory)
    return models


def plan(**item):
    base = {"ref": "t1", "category": "price", "priority": "normal", "reply": "Dạ cảm ơn anh/chị đã hỏi.",
            "template_refs": ["q1"], "needs_owner": False, "reason": ""}
    return {"summary": "Một tin hỏi giờ mở cửa.", "items": [base | item], "notes": []}


def rows(ctx, table):
    with ctx["admin"].connect() as c:
        return [dict(r) for r in c.execute(text(f"SELECT * FROM {table} WHERE organization_id=:a ORDER BY 1"), ctx).mappings()]


def test_nc_054_01_ticket_masks_contacts_admin_only(cctx):
    owner = sign_in(cctx)
    r = ticket(owner)
    assert r.status_code == 201, r.text
    assert r.json()["masked_values"] == 2
    (row,) = rows(cctx, "support_tickets")
    assert "0912345678" not in row["message"] and "lan@example.com" not in row["message"] and "[REDACTED]" in row["message"]
    # No category or priority from staff: priority left for triage, due time from the normal default.
    assert row["priority"] is None and row["due_at"] - row["received_at"] == timedelta(hours=24)
    assert ticket(owner, category="complaint", message="Máy in hỏng ngay ngày đầu").json()["priority"] == "high"
    for bad in ({"channel": "sms"}, {"message": " "}, {"received_at": (datetime.now(UTC) + timedelta(days=1)).isoformat()},
                {"received_at": (datetime.now(UTC) - timedelta(days=91)).isoformat()}, {"category": "x"}):
        assert ticket(owner, **bad).status_code == 422, bad
    with tenant_transaction(engine(), TenantContext(cctx["a"])) as c:
        event = c.execute(text("SELECT metadata FROM audit_events WHERE action='support.ticket_create' LIMIT 1")).scalar()
    assert SECRET_NAME not in json.dumps(event, ensure_ascii=False) and "mở cửa" not in json.dumps(event, ensure_ascii=False)
    operator = as_role(cctx, "operator")
    assert operator.get("/org/support").status_code == 403 and ticket(operator).status_code == 403


def test_nc_054_02_status_moves_forward_and_rows_stay(cctx):
    owner = sign_in(cctx)
    tid = ticket(owner).json()["id"]
    assert owner.post(f"/org/support/tickets/{tid}/answer", json={"reply": "Dạ 8h ạ, gọi 0987654321"}).status_code == 200
    assert owner.post(f"/org/support/tickets/{tid}/answer", json={}).status_code == 409
    (row,) = rows(cctx, "support_tickets")
    assert row["status"] == "answered" and "0987654321" not in row["reply"]
    # The first answer is kept as recorded, even before the ticket is closed.
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(cctx["a"])) as c:
        c.execute(text("UPDATE support_tickets SET reply='khác'"))
    assert owner.post(f"/org/support/tickets/{tid}/close").status_code == 200
    assert owner.post(f"/org/support/tickets/{tid}/close").status_code == 409
    for sql in ("UPDATE support_tickets SET status='open'", "UPDATE support_tickets SET reply='khác'",
                "DELETE FROM support_tickets"):
        with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(cctx["a"])) as c:
            c.execute(text(sql))
    view = owner.get("/org/support").json()
    assert view["metrics"]["answered_recent"] == 1 and view["metrics"]["open"] == 0
    assert view["metrics"]["median_first_response_minutes"] is not None


def test_nc_054_03_templates_owner_only_immutable(cctx):
    admin = as_role(cctx, "admin")
    assert template(admin).status_code == 403
    owner = sign_in(cctx)
    tid = template(owner).json()["id"]
    assert owner.post(f"/org/support/templates/{tid}/retire").status_code == 200
    assert owner.post(f"/org/support/templates/{tid}/retire").status_code == 409
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(cctx["a"])) as c:
        c.execute(text("UPDATE support_templates SET answer='Giảm 50%'"))
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(cctx["a"])) as c:
        c.execute(text("UPDATE support_templates SET status='active'"))


def test_nc_054_04_messages_reach_model_only_when_policy_allows(cctx, monkeypatch):
    owner = sign_in(cctx)
    ticket(owner)
    models = capture(monkeypatch, plan())
    run, error = tf.run_worker(cctx)
    assert error is None, error
    [report] = tf.reports(cctx)
    assert not models and report["kind"] == "customer_care"
    data = report["report"]
    assert data["messages_sent_to_model"] is False and data["drafts"] == [] and "support_message" in data["summary"]
    assert data["metrics"]["open"] == 1 and tf.run_status(cctx, run).status == "done"


def test_nc_054_05_drafts_quote_templates_name_never_sent(cctx, monkeypatch):
    owner = sign_in(cctx)
    allow_messages(cctx)
    tid = ticket(owner).json()["id"]
    template(owner)
    models = capture(monkeypatch, plan())
    _run, error = tf.run_worker(cctx)
    assert error is None, error
    prompt = models[0].prompts[0]
    assert "mở cửa mấy giờ" in prompt and SECRET_NAME not in prompt
    for hidden in ("0912345678", "lan@example.com", "028 1234 5678", ANSWER):
        assert hidden not in prompt
    [report] = tf.reports(cctx)
    (draft,) = report["report"]["drafts"]
    assert draft["ticket_id"] == tid and draft["reply"].endswith(ANSWER) and draft["templates"] == ["Giờ mở cửa"]
    assert SECRET_NAME not in json.dumps(report["report"], ensure_ascii=False)
    (row,) = rows(cctx, "support_tickets")
    # Blank category filled by the agent; nothing was sent or approved.
    assert row["category"] == "price" and row["status"] == "open"
    with cctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM approvals WHERE organization_id=:a AND action_type LIKE 'outbound.%'"), cctx) == 0
    # The reply can become an owner-approved e-mail (ONE-042 flow).
    r = owner.post("/org/outbound/prepare", json={"report_id": str(report["id"]), "draft_index": 0, "to": "khach@example.invalid",
                                                  "subject": draft["subject"], "body": draft["reply"]})
    assert r.status_code == 201, r.text


def test_nc_054_06_staff_values_win_over_agent(cctx, monkeypatch):
    owner = sign_in(cctx)
    allow_messages(cctx)
    ticket(owner, category="complaint", priority="high")
    capture(monkeypatch, plan(category="other", priority="low", template_refs=[]))
    assert tf.run_worker(cctx)[1] is None
    (row,) = rows(cctx, "support_tickets")
    assert (row["category"], row["priority"]) == ("complaint", "high")


def test_nc_054_09_agent_priority_used_when_staff_left_it_blank(cctx, monkeypatch):
    owner = sign_in(cctx)
    allow_messages(cctx)
    ticket(owner)
    capture(monkeypatch, plan(category="complaint", priority="high", template_refs=[]))
    assert tf.run_worker(cctx)[1] is None
    (row,) = rows(cctx, "support_tickets")
    assert (row["category"], row["priority"]) == ("complaint", "high")
    assert row["due_at"] - row["received_at"] == timedelta(hours=4)


def test_nc_054_10_only_admins_assign_customer_care(cctx):
    body = {"title": "Trả lời khách", "input": {"max_tickets": 5}, "assignee_type": "agent", "agent_id": str(cctx["agent"])}
    for role, status in (("viewer", 403), ("operator", 403), ("admin", 201)):
        member = as_role(cctx, role)
        r = member.post("/org/tasks", json=body, headers={"Idempotency-Key": str(uuid4())})
        assert r.status_code == status, (role, r.text)


@pytest.mark.parametrize(("case", "bad"), [
    ("unknown_ticket", plan(ref="t9")),
    ("unknown_template", plan(template_refs=["q9"])),
    ("digits", plan(reply="Mở cửa lúc 8 giờ")),
    ("link", plan(reply="Xem cuahang.vn nhé")),
    ("price_words", plan(reply="Giá năm trăm nghìn đồng")),
    ("duplicate", plan() | {"items": [plan()["items"][0]] * 2}),
    ("extra_field", plan(send=True)),
])
def test_nc_054_07_invalid_output_rejected(cctx, monkeypatch, case, bad):
    owner = sign_in(cctx)
    allow_messages(cctx)
    ticket(owner)
    template(owner)
    models = capture(monkeypatch, bad)
    run, error = tf.run_worker(cctx)
    assert error is not None, case
    assert tf.reports(cctx) == [] and tf.run_status(cctx, run).status == "failed" and models[0].calls == tf.ATTEMPTS


def test_nc_054_08_report_admin_only_and_schedule(cctx, monkeypatch):
    owner = sign_in(cctx)
    allow_messages(cctx)
    ticket(owner)
    capture(monkeypatch, plan(template_refs=[]))
    assert tf.run_worker(cctx)[1] is None
    [report] = tf.reports(cctx)
    assert str(report["id"]) in owner.get(f"/org/tasks/{cctx['worker_task']}/reports").text
    viewer = as_role(cctx, "operator")
    listed = viewer.get(f"/org/tasks/{cctx['worker_task']}/reports")
    assert listed.status_code == 200 and str(report["id"]) not in listed.text
    data = scheduler.build_input("customer_care", {"max_tickets": 5}, None, datetime(2026, 12, 9).date())
    assert data == {"max_tickets": 5}
    with pytest.raises(ValueError):
        scheduler.build_input("customer_care", {"max_tickets": 99}, None, datetime(2026, 12, 9).date())


def test_support_rules():
    assert support.mask("Gọi 0912 345 678 nhé")[1] >= 1
    assert support.default_priority("complaint") == "high" and support.default_priority(None) == "normal"
    with pytest.raises(ValueError):
        cc.parse_input({"max_tickets": 0})
    assert cc.parse_input({}) == {"max_tickets": 15, "max_reviews": 10, "max_chats": 15, "note": ""}
