"""ONE-042 (ADR-0005): owner-approved e-mail from agent drafts, SMTP channel, limits, reconciliation."""
import json
import smtplib
from email import message_from_bytes, policy
from uuid import uuid4

import egress
import outbound
import outbound_email
import pytest
import text_guard
from channels import FakeIdempotent, RejectedDelivery, UnknownDelivery
from main import engine
from sqlalchemy import text
from test_approvals import actx as approval_context
from test_approvals import app_db, login, make_second_admin
from test_approvals import context as auth_context

context = auth_context
actx = approval_context
CONFIG = {"host": "smtp.example.com", "port": 465, "user": "shop@example.com", "password": "app-password",
          "from_name": "Cửa hàng", "from_addr": "shop@example.com"}
SALES_REPORT = {"status": "draft_not_sent", "drafts": [
    {"customer_name": "Khách A", "subject": "Nhắc lịch mua lại", "message": "Chào Khách A, cần mực in thì báo em nhé."},
    {"customer_name": "Khách B", "subject": "Nhắc lịch", "message": "Chào Khách B."}]}


@pytest.fixture
def octx(actx):
    ctx = actx
    ctx["admin2"] = make_second_admin(ctx)
    ctx["report"] = uuid4()
    run = uuid4()
    with ctx["admin"].begin() as c:
        # Test-only: skip the active-run trigger to store a finished agent's report directly.
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""INSERT INTO task_runs(id,organization_id,task_id,attempt,worker_id,status,agent_id)
          VALUES (:id,:o,:t,1,:w,'done',:a)"""), {"id": run, "o": ctx["a"], "t": ctx["task"], "w": uuid4(), "a": ctx["agent"]})
        c.execute(text("""INSERT INTO agent_reports(id,organization_id,task_id,task_run_id,agent_id,kind,report,actual_minor)
          VALUES (:id,:o,:t,:r,:a,'sales',CAST(:rep AS jsonb),0)"""),
          {"id": ctx["report"], "o": ctx["a"], "t": ctx["task"], "r": run, "a": ctx["agent"], "rep": json.dumps(SALES_REPORT)})
    yield ctx
    ctx["admin2"].close()
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM outbound_actions WHERE organization_id=:o"), {"o": ctx["a"]})
        c.execute(text("DELETE FROM approvals WHERE organization_id=:o"), {"o": ctx["a"]})
        c.execute(text("DELETE FROM agent_reports WHERE organization_id=:o"), {"o": ctx["a"]})
        c.execute(text("DELETE FROM task_runs WHERE organization_id=:o"), {"o": ctx["a"]})


def prepare(client, ctx, **overrides):
    body = {"report_id": str(ctx["report"]), "draft_index": 0, "to": "khach.a@example.com",
            "subject": "Nhắc lịch mua lại", "body": "Chào Khách A, cần mực in thì báo em nhé."} | overrides
    return client.post("/org/outbound/prepare", json=body)


def decide(client, approval_id, decision="approved"):
    return client.post(f"/org/approvals/{approval_id}/decide", json={"decision": decision})


def outbound_rows(ctx):
    with ctx["admin"].connect() as c:
        return [dict(r) for r in c.execute(text("SELECT * FROM outbound_actions WHERE organization_id=:o ORDER BY created_at"),
                                           {"o": ctx["a"]}).mappings()]


def audit_rows(ctx, action):
    with ctx["admin"].connect() as c:
        return [dict(r) for r in c.execute(text("""SELECT actor_type,actor_id,metadata FROM audit_events
          WHERE organization_id=:o AND action=:a ORDER BY created_at"""), {"o": ctx["a"], "a": action}).mappings()]


def test_nc_042_01_prepare_proposed_by_agent_owner_decides(octx):
    ctx = octx
    result = prepare(ctx["admin2"], ctx, body="Chào Khách A, đã sửa lời chào.")
    assert result.status_code == 201
    approval = result.json()
    assert approval["action_type"] == "outbound.email" and approval["status"] == "pending"
    assert approval["requested_by_type"] == "agent" and approval["requested_by"] == str(ctx["agent"])
    assert approval["action_payload"]["source"] == {"report_id": str(ctx["report"]), "draft_index": 0, "kind": "sales"}
    events = audit_rows(ctx, "outbound.prepare")
    assert len(events) == 1 and events[0]["metadata"]["edited"] is True
    dumped = json.dumps(events[0]["metadata"], ensure_ascii=False)
    assert "khach.a@example.com" not in dumped and "đã sửa" not in dumped
    # An admin may prepare but not decide: anything leaving the system is the owner's call.
    assert decide(ctx["admin2"], approval["id"]).status_code == 403
    assert outbound_rows(ctx) == []
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    rows = outbound_rows(ctx)
    assert [(r["status"], r["channel"]) for r in rows] == [("pending", "email")]


def test_nc_042_02_roles_and_payload_visibility(octx):
    ctx = octx
    approval = prepare(ctx["owner_client"], ctx).json()
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='operator' WHERE id=:id"), {"id": ctx["member_viewer"]})
    operator = login(ctx, ctx["email_viewer"])
    assert prepare(operator, ctx).status_code == 403
    assert operator.get("/org/outbound").status_code == 403
    assert operator.get(f"/org/approvals/{approval['id']}").json()["action_payload"] == {"hidden": True}
    assert all(r["action_payload"] == {"hidden": True} for r in operator.get("/org/approvals").json()
               if r["action_type"].startswith("outbound."))
    assert ctx["owner_client"].get(f"/org/approvals/{approval['id']}").json()["action_payload"]["to"] == "khach.a@example.com"
    operator.close()


@pytest.mark.parametrize("change", [
    {"to": "not-an-email"}, {"to": "a@example.com\nBcc: b@example.com"}, {"to": "a@example.com, b@example.com"},
    {"subject": "Hi\r\nBcc: x@example.com"}, {"body": " "}, {"body": "x" * 5001}, {"draft_index": 7}])
def test_nc_042_03_prepare_rejects_bad_input(octx, change):
    assert prepare(octx["owner_client"], octx, **change).status_code in (404, 422)
    assert audit_rows(octx, "outbound.prepare") == []


def test_nc_042_04_other_org_and_non_draft_reports_are_hidden(octx):
    ctx = octx
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE agent_reports SET kind='finance' WHERE id=:id"), {"id": ctx["report"]})
    assert prepare(ctx["owner_client"], ctx).status_code == 404
    assert prepare(ctx["owner_client"], ctx, report_id=str(uuid4())).status_code == 404


def test_nc_042_05_decide_revalidates_payload(octx):
    ctx = octx
    bad = ctx["admin2"].post("/org/approvals", json={"task_id": ctx["task"], "action_type": "outbound.email",
                                                     "action_payload": {"to": "a@example.com", "body": "x", "bcc": "b@example.com"}})
    assert bad.status_code == 201
    assert decide(ctx["owner_client"], bad.json()["id"]).status_code == 409
    assert ctx["owner_client"].get(f"/org/approvals/{bad.json()['id']}").json()["status"] == "pending"
    assert outbound_rows(ctx) == []
    # Rejecting needs no valid payload.
    assert decide(ctx["owner_client"], bad.json()["id"], "rejected").status_code == 200


def test_nc_042_06_daily_limit_and_duplicates(octx, monkeypatch):
    ctx = octx
    monkeypatch.setenv("OUTBOUND_DAILY_LIMIT", "1")
    first = prepare(ctx["admin2"], ctx).json()
    assert prepare(ctx["admin2"], ctx).status_code == 409  # same message already waiting
    second = prepare(ctx["admin2"], ctx, draft_index=1, to="khach.b@example.com", body="Chào Khách B.").json()
    assert decide(ctx["owner_client"], first["id"]).status_code == 200
    assert decide(ctx["owner_client"], second["id"]).status_code == 409
    assert len(outbound_rows(ctx)) == 1
    assert ctx["owner_client"].get(f"/org/approvals/{second['id']}").json()["status"] == "pending"
    monkeypatch.setenv("OUTBOUND_DAILY_LIMIT", "5")
    assert decide(ctx["owner_client"], second["id"]).status_code == 200
    # The same message to the same person again within 24 hours is refused at approval.
    again = prepare(ctx["admin2"], ctx).json()
    assert decide(ctx["owner_client"], again["id"]).status_code == 409
    assert len(outbound_rows(ctx)) == 2


def test_daily_limit_defaults_and_bounds():
    assert outbound_email.daily_limit({}) == 30
    assert outbound_email.daily_limit({"OUTBOUND_DAILY_LIMIT": "abc"}) == 30
    assert outbound_email.daily_limit({"OUTBOUND_DAILY_LIMIT": "99999"}) == 500
    assert outbound_email.daily_limit({"OUTBOUND_DAILY_LIMIT": "-3"}) == 0


def test_nc_042_07_owner_reconciles_unknown_delivery(octx):
    ctx = octx
    approval = prepare(ctx["admin2"], ctx).json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    action = outbound_rows(ctx)[0]["id"]
    url = f"/org/outbound/{action}/reconcile"
    assert ctx["owner_client"].post(url, json={"result": "sent"}).status_code == 409  # still pending
    app_db(ctx["a"], "UPDATE outbound_actions SET status='sending' WHERE id=:id", {"id": action})
    app_db(ctx["a"], "UPDATE outbound_actions SET status='needs_reconciliation',last_error_code='delivery_unknown' WHERE id=:id", {"id": action})
    assert ctx["admin2"].post(url, json={"result": "sent"}).status_code == 403
    assert ctx["owner_client"].post(url, json={"result": "maybe"}).status_code == 422
    assert ctx["owner_client"].post(url, json={"result": "failed"}).status_code == 200
    assert ctx["owner_client"].post(url, json={"result": "sent"}).status_code == 409
    row = outbound_rows(ctx)[0]
    assert row["status"] == "failed" and row["last_error_code"] == "owner_marked_failed"
    assert [e["metadata"]["result"] for e in audit_rows(ctx, "outbound.reconcile")] == ["failed"]
    listed = ctx["admin2"].get("/org/outbound").json()
    assert listed[0]["id"] == str(action) and listed[0]["recipient"] == "khach.a@example.com"


class FakeSMTP:
    def __init__(self, *, starttls=True, login_error=None, rcpt_code=250, data_result=(250, b"queued"), data_error=None):
        self.starttls_ok = starttls
        self.login_error = login_error
        self.rcpt_code = rcpt_code
        self.data_result = data_result
        self.data_error = data_error
        self.calls = []
        self.messages = []

    def ehlo(self):
        self.calls.append("ehlo")

    def has_extn(self, name):
        return name == "starttls" and self.starttls_ok

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append("login")
        if self.login_error:
            raise self.login_error

    def mail(self, sender):
        self.calls.append("mail")
        return 250, b"ok"

    def rcpt(self, recipient):
        self.calls.append(("rcpt", recipient))
        return self.rcpt_code, b""

    def data(self, raw):
        self.calls.append("data")
        self.messages.append(raw)
        if self.data_error:
            raise self.data_error
        return self.data_result

    def quit(self):
        self.calls.append("quit")

    def close(self):
        self.calls.append("close")


def channel(fake, config=None, resolve=None):
    opened = []

    def factory(host, port, address, context):
        opened.append((host, port, address))
        return fake

    ch = outbound_email.SmtpChannel(config or CONFIG, resolve=resolve or (lambda h, p: ["93.184.216.34"]), smtp_factory=factory)
    return ch, opened


PAYLOAD = {"to": "khach.a@example.com", "subject": "Nhắc lịch", "body": "Chào anh,\nCần mực in thì báo em.",
           "source": {"report_id": str(uuid4()), "draft_index": 0, "kind": "sales"}}


def test_smtp_sends_one_plain_message():
    fake = FakeSMTP()
    ch, opened = channel(fake)
    key = uuid4()
    message_id = ch.send(key, PAYLOAD)
    assert opened == [("smtp.example.com", 465, "93.184.216.34")]
    assert [c for c in fake.calls if c != "ehlo"] == ["login", "mail", ("rcpt", "khach.a@example.com"), "data", "quit"]
    msg = message_from_bytes(fake.messages[0], policy=policy.default)
    assert msg["To"] == "khach.a@example.com" and msg["Cc"] is None and msg["Bcc"] is None
    assert msg["Message-ID"] == f"<{key}@example.com>" and message_id == f"{key}@example.com"
    assert msg.get_content_type() == "text/plain" and not msg.is_multipart()
    assert "Cần mực in" in msg.get_payload(decode=True).decode()


def test_smtp_587_requires_starttls():
    fake = FakeSMTP(starttls=False)
    ch, _ = channel(fake, CONFIG | {"port": 587})
    with pytest.raises(RejectedDelivery) as error:
        ch.send(uuid4(), PAYLOAD)
    assert error.value.code == "tls_unavailable" and "login" not in fake.calls and "data" not in fake.calls
    ok = FakeSMTP()
    ch, _ = channel(ok, CONFIG | {"port": 587})
    ch.send(uuid4(), PAYLOAD)
    assert ok.calls.index("starttls") < ok.calls.index("login")


@pytest.mark.parametrize(("fake", "code"), [
    (FakeSMTP(login_error=smtplib.SMTPAuthenticationError(535, b"bad")), "auth_failed"),
    (FakeSMTP(rcpt_code=550), "recipient_refused"),
    (FakeSMTP(data_error=smtplib.SMTPDataError(554, b"no")), "data_refused"),
    (FakeSMTP(data_result=(552, b"too big")), "data_refused")])
def test_smtp_definite_refusals(fake, code):
    ch, _ = channel(fake)
    with pytest.raises(RejectedDelivery) as error:
        ch.send(uuid4(), PAYLOAD)
    assert error.value.code == code


@pytest.mark.parametrize("fake", [FakeSMTP(data_error=smtplib.SMTPServerDisconnected()),
                                  FakeSMTP(data_error=TimeoutError()), FakeSMTP(data_result=(299, b"?"))])
def test_smtp_ambiguous_after_body_is_unknown(fake):
    ch, _ = channel(fake)
    with pytest.raises(UnknownDelivery):
        ch.send(uuid4(), PAYLOAD)


def test_smtp_refuses_before_connecting():
    fake = FakeSMTP()

    def refuse(host, port):
        raise egress.EgressError("private")

    ch, opened = channel(fake, resolve=refuse)
    with pytest.raises(RejectedDelivery) as error:
        ch.send(uuid4(), PAYLOAD)
    assert error.value.code == "egress_refused" and opened == []
    ch, opened = channel(fake)
    for bad in ({**PAYLOAD, "to": "a@example.com\r\nBcc: b@example.com"}, {**PAYLOAD, "cc": "b@example.com"},
                {**PAYLOAD, "subject": "x" * 151}):
        with pytest.raises(RejectedDelivery) as error:
            ch.send(uuid4(), bad)
        assert error.value.code == "invalid_payload"
    assert opened == []


def test_config_and_registry():
    env = {"SMTP_HOST": "smtp.gmail.com", "SMTP_PORT": "465", "SMTP_USER": "shop@gmail.com",
           "SMTP_PASSWORD": "secret-app-password", "SMTP_FROM": "Cửa hàng <shop@gmail.com>"}
    config = outbound_email.load_config(env)
    assert config["from_addr"] == "shop@gmail.com" and config["port"] == 465
    for broken in ({"SMTP_PORT": "25"}, {"SMTP_HOST": "localhost"}, {"SMTP_PASSWORD": ""}, {"SMTP_FROM": "nobody"},
                   {"SMTP_HOST": "smtp.gmail.com:25"}):
        with pytest.raises(outbound_email.ConfigError) as error:
            outbound_email.load_config(env | broken)
        assert "secret-app-password" not in str(error.value)
    fakes = {"email": FakeIdempotent("email"), "zalo": FakeIdempotent("zalo")}
    assert outbound_email.channels_from_env({}, fakes) == ({}, None)
    assert outbound_email.channels_from_env({"OUTBOUND_FAKE_HANDLER": "1"}, fakes)[0] == fakes
    real, error = outbound_email.channels_from_env(env | {"OUTBOUND_EMAIL_ENABLED": "1", "OUTBOUND_FAKE_HANDLER": "1"}, fakes)
    assert set(real) == {"email"} and isinstance(real["email"], outbound_email.SmtpChannel) and error is None
    off, error = outbound_email.channels_from_env({"OUTBOUND_EMAIL_ENABLED": "1", "OUTBOUND_FAKE_HANDLER": "1"}, fakes)
    assert off == {} and error


def test_nc_042_08_unknown_smtp_outcome_is_never_resent(octx):
    ctx = octx
    approval = prepare(ctx["admin2"], ctx).json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    fake = FakeSMTP(data_error=smtplib.SMTPServerDisconnected())
    ch, opened = channel(fake)
    worker = uuid4()
    assert outbound.process_next(engine(), ctx["a"], worker, {"email": ch}) == "needs_reconciliation"
    row = outbound_rows(ctx)[0]
    assert row["status"] == "needs_reconciliation" and row["last_error_code"] == "delivery_unknown"
    assert row["delivery_mode"] == "no_lookup"
    assert outbound.process_next(engine(), ctx["a"], worker, {"email": ch}) == "idle"
    assert len(opened) == 1 and fake.calls.count("data") == 1


def test_nc_042_09_refused_smtp_ends_failed_with_code(octx):
    ctx = octx
    approval = prepare(ctx["admin2"], ctx).json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    ch, _ = channel(FakeSMTP(rcpt_code=550))
    assert outbound.process_next(engine(), ctx["a"], uuid4(), {"email": ch}) == "failed"
    row = outbound_rows(ctx)[0]
    assert row["status"] == "failed" and row["last_error_code"] == "recipient_refused"
    assert outbound.process_next(engine(), ctx["a"], uuid4(), {"email": ch}) == "idle"


def test_nc_042_10_sent_message_matches_the_approved_text(octx):
    ctx = octx
    approval = prepare(ctx["admin2"], ctx, subject="Tiêu đề đã duyệt", body="Nội dung đã duyệt.").json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    fake = FakeSMTP()
    ch, _ = channel(fake)
    assert outbound.process_next(engine(), ctx["a"], uuid4(), {"email": ch}) == "sent"
    msg = message_from_bytes(fake.messages[0], policy=policy.default)
    assert msg["Subject"] == "Tiêu đề đã duyệt" and msg.get_payload(decode=True).decode().strip() == "Nội dung đã duyệt."
    assert outbound_rows(ctx)[0]["status"] == "sent"


@pytest.mark.parametrize("value", ["hơn một nghìn đơn mỗi tháng", "ba ngàn khách hàng tin dùng", "nửa triệu lượt xem"])
def test_price_words_allow_counts(value):
    assert text_guard.no_price(value) == value


@pytest.mark.parametrize("value", ["giá chỉ một triệu", "năm trăm nghìn đồng", "hai triệu năm trăm nghìn", "một triệu."])
def test_price_words_still_block_prices(value):
    with pytest.raises(ValueError):
        text_guard.no_price(value)
