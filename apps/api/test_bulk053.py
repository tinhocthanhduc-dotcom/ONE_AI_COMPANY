"""ONE-053 (ADR-0006 D6, Founder point 2; Decree 91/2020): owner-approved bulk e-mail through Brevo.
Synthetic addresses (example.invalid) and a fake Brevo transport only; nothing leaves the machine."""
import json
from uuid import uuid4

import consents
import httpx
import outbound
import outbound_brevo as bulk
import pytest
import secret_box
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_consents052 import HASH_KEY, add
from test_outbound042 import audit_rows, decide, outbound_rows
from test_outbound046 import KEYS, actx, context, wctx  # noqa: F401  (fixtures)

API_KEY = "xkeysib-" + "a1" * 32 + "-" + "B" * 16
BASE = "https://one.example.invalid"
SENDER = {"sender_email": "Shop@Example.invalid", "sender_name": "Tin Học Thành Đức", "phone": "028 1234 5678",
          "address": "15 Đường Số 1, TP. Hồ Chí Minh", "website": "https://shop.example.invalid"}


@pytest.fixture
def bctx(wctx, monkeypatch):  # noqa: F811
    ctx = wctx
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", HASH_KEY)
    yield ctx
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("bulk_email_recipients", "contact_consents"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a,:b)"), {"a": ctx["a"], "b": ctx["b"]})


def connect(client, **overrides):
    return client.post("/org/channels/brevo", json=SENDER | {"api_key": API_KEY} | overrides)


def people(ctx, *names, source="form"):
    ids = []
    for name in names:
        r = add(ctx["owner_client"], address=f"{name}@example.invalid", source=source)
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    return ids


def prepare(client, ctx, **overrides):
    body = {"report_id": str(ctx["report"]), "draft_index": 0, "subject": "Khuyến mãi mực in tháng 12",
            "body": "Chào anh chị,\n\nGiảm 10% mực in chính hãng."} | overrides
    return client.post("/org/outbound/email-bulk/prepare", json=body)


def approved(ctx, **overrides):
    approval = prepare(ctx["admin2"], ctx, **overrides)
    assert approval.status_code == 201, approval.text
    assert decide(ctx["owner_client"], approval.json()["id"]).status_code == 200
    return approval.json()


class FakeBrevo:
    def __init__(self, statuses=None):
        self.statuses, self.requests = list(statuses or []), []

    def handler(self, request):
        self.requests.append(request)
        status = self.statuses.pop(0) if self.statuses else 201
        if status == "drop":
            raise httpx.ReadTimeout("lost")
        if status == "refuse":
            raise httpx.ConnectError("refused")
        return httpx.Response(status, json={"messageId": f"<{len(self.requests)}@smtp-relay.mailin.fr>"} if status == 201 else {})

    def channel(self, ctx, **kw):
        factory = lambda: httpx.Client(transport=httpx.MockTransport(self.handler))
        return bulk.BrevoChannel(engine(), ctx["a"], KEYS[1], BASE, client_factory=factory, **kw)

    def bodies(self):
        return [json.loads(r.content) for r in self.requests]


def run(ctx, fake, **kw):
    return outbound.process_next(engine(), ctx["a"], uuid4(), {"brevo": fake.channel(ctx, **kw)})


def recipients(ctx):
    with ctx["admin"].connect() as c:
        return {str(r["consent_id"]): dict(r) for r in c.execute(text("""SELECT * FROM bulk_email_recipients
          WHERE organization_id=:o"""), {"o": ctx["a"]}).mappings()}


def test_nc_053_01_connection_owner_only_key_sealed(bctx):
    ctx = bctx
    assert connect(ctx["admin2"]).status_code == 403
    for bad in ({"api_key": "x" * 40}, {"sender_email": "nope"}, {"phone": "abc"}, {"sender_name": "<b>x</b>"},
                {"address": ""}, {"website": "javascript:alert(1)"}):
        assert connect(ctx["owner_client"], **bad).status_code == 422, bad
    view = connect(ctx["owner_client"]).json()
    assert view["sender_email"] == "shop@example.invalid" and view["has_secret"] and view["address"] == SENDER["address"]
    assert API_KEY not in json.dumps(view) and API_KEY not in json.dumps(ctx["admin2"].get("/org/channels").json())
    assert API_KEY not in json.dumps(audit_rows(ctx, "channel.set"), default=str)
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("SELECT secret_ciphertext FROM channel_connections"))


def test_nc_053_02_prepare_one_text_one_filtered_list(bctx, monkeypatch):
    ctx = bctx
    a, b, gone, web = people(ctx, "an", "binh", "chi") + people(ctx, "dung", source="website")
    phone = add(ctx["owner_client"], address="0901234567", channel="phone").json()["id"]
    assert prepare(ctx["admin2"], ctx).status_code == 409  # no Brevo connection
    assert connect(ctx["owner_client"]).status_code == 201
    assert ctx["owner_client"].post(f"/org/consents/{gone}/withdraw").status_code == 200
    first = prepare(ctx["admin2"], ctx)
    assert first.status_code == 201, first.text
    payload = first.json()["action_payload"]
    # Withdrawn, phone and self sign-up (no double opt-in yet) people are left out; ids sorted.
    assert payload["consent_ids"] == sorted([a, b]) and first.json()["action_type"] == bulk.ACTION_TYPE
    assert payload["subject"] == "[QC] Khuyến mãi mực in tháng 12"
    assert "Điện thoại: 028 1234 5678" in payload["footer"] and "Địa chỉ: 15 Đường Số 1" in payload["footer"]
    assert prepare(ctx["admin2"], ctx).status_code == 409  # same batch pending
    for ids in ([a, gone], [a, phone], [a, web], [a, str(uuid4())]):
        assert prepare(ctx["admin2"], ctx, consent_ids=ids).status_code == 422, ids
    picked = prepare(ctx["admin2"], ctx, consent_ids=[b], subject="[qc]  Chỉ một người")
    assert picked.status_code == 201 and picked.json()["action_payload"]["subject"] == "[QC] Chỉ một người"
    assert prepare(ctx["admin2"], ctx, consent_ids=[str(uuid4()) for _ in range(201)]).status_code == 422
    monkeypatch.setattr(bulk, "MAX_RECIPIENTS", 1)
    assert prepare(ctx["admin2"], ctx, subject="Khác").status_code == 422  # too many: pick at most 200
    assert decide(ctx["admin2"], first.json()["id"]).status_code == 403  # owner only
    event = audit_rows(ctx, "outbound.prepare")[-1]["metadata"]
    assert event["recipients"] == 1 and "example.invalid" not in json.dumps(audit_rows(ctx, "outbound.prepare"), default=str)


def test_nc_053_03_one_mail_per_person_with_label_sender_and_one_click_unsubscribe(bctx):
    ctx = bctx
    ids = sorted(people(ctx, "an", "binh"))
    connect(ctx["owner_client"])
    approved(ctx)
    fake = FakeBrevo()
    assert run(ctx, fake) == "sent"
    assert len(fake.requests) == 2 and all(r.url.host == "api.brevo.com" and r.headers["api-key"] == API_KEY
                                           for r in fake.requests)
    for body, consent_id in zip(fake.bodies(), ids, strict=True):
        assert len(body["to"]) == 1 and body["to"][0]["email"].endswith("@example.invalid")
        assert body["sender"] == {"email": "shop@example.invalid", "name": SENDER["sender_name"]}
        assert body["subject"].startswith("[QC] ")
        url = BASE + consents.unsubscribe_path(ctx["a"], consent_id)
        assert body["headers"]["List-Unsubscribe"] == f"<{url}>"
        assert body["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
        plain = body["textContent"]
        # Body, then the sender block, then the opt-out line last (Decree 91/2020 Art. 19, 20).
        assert plain.index("Giảm 10%") < plain.index("Điện thoại:") < plain.index("từ chối nhận mọi thư quảng cáo")
        assert plain.rstrip().endswith(url) and url in body["htmlContent"]
    assert {body["to"][0]["email"] for body in fake.bodies()} == {"an@example.invalid", "binh@example.invalid"}
    rows = recipients(ctx)
    assert {r["status"] for r in rows.values()} == {"sent"} and all(r["provider_message_id"] for r in rows.values())
    assert outbound_rows(ctx)[-1]["provider_message_id"] == "brevo:2/2"
    view = ctx["admin2"].get(f"/org/outbound/{outbound_rows(ctx)[-1]['id']}/recipients").json()
    assert view["counts"] == {"sent": 2} and "an@example.invalid" not in json.dumps(view, default=str)
    assert ctx["admin2"].get("/org/outbound").json()[0]["recipient"] == "2 người nhận"


def test_nc_053_04_withdrawn_or_erased_after_approval_never_mailed(bctx):
    ctx = bctx
    a, b, _c = people(ctx, "an", "binh", "chi")
    connect(ctx["owner_client"])
    approved(ctx)
    assert ctx["owner_client"].post(f"/org/consents/{a}/withdraw").status_code == 200
    assert ctx["owner_client"].post(f"/org/consents/{b}/erase").status_code == 200
    fake = FakeBrevo()
    assert run(ctx, fake) == "sent"
    assert [body["to"][0]["email"] for body in fake.bodies()] == ["chi@example.invalid"]
    rows = recipients(ctx)
    assert rows[a]["status"] == rows[b]["status"] == "skipped" and rows[a]["error_code"] == "not_granted"


def test_nc_053_05_database_serves_addresses_only_while_sending_and_approved(bctx):
    ctx = bctx
    a, other = people(ctx, "an", "binh")
    connect(ctx["owner_client"])
    approved(ctx, consent_ids=[a])
    action = outbound_rows(ctx)[-1]
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        # Pending (not being sent): nothing.
        assert c.execute(text("SELECT * FROM outbound_consent_address(:k, :id)"),
                         {"k": action["execution_key"], "id": a}).first() is None
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(text("SELECT address_sealed FROM contact_consents"))
    with ctx["admin"].begin() as c:
        c.execute(text("""UPDATE outbound_actions SET status='sending',claimed_by=:w,attempts=1,
          lease_expires_at=now()+interval '5 minutes' WHERE id=:id"""), {"w": uuid4(), "id": action["id"]})
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        row = c.execute(text("SELECT * FROM outbound_consent_address(:k, :id)"), {"k": action["execution_key"], "id": a}).first()
        assert secret_box.open_sealed(KEYS[1], row[0], ctx["a"], a, row[1]) == "an@example.invalid"
        # A person not named in the approval: nothing.
        assert c.execute(text("SELECT * FROM outbound_consent_address(:k, :id)"),
                         {"k": action["execution_key"], "id": other}).first() is None
    with tenant_transaction(engine(), TenantContext(ctx["b"])) as c:  # another tenant: nothing
        assert c.execute(text("SELECT * FROM outbound_consent_address(:k, :id)"),
                         {"k": action["execution_key"], "id": a}).first() is None


def test_nc_053_06_one_mail_per_person_per_day(bctx):
    ctx = bctx
    a, _b = people(ctx, "an", "binh")
    connect(ctx["owner_client"])
    approved(ctx, consent_ids=[a])
    assert run(ctx, FakeBrevo()) == "sent"
    approved(ctx, subject="Bài khác")
    fake = FakeBrevo()
    assert run(ctx, fake) == "sent"
    assert [body["to"][0]["email"] for body in fake.bodies()] == ["binh@example.invalid"]
    second = outbound_rows(ctx)[-1]["id"]
    with ctx["admin"].connect() as c:
        code = c.scalar(text("SELECT error_code FROM bulk_email_recipients WHERE action_id=:id AND consent_id=:c"),
                        {"id": second, "c": a})
    assert code == "recent_email"


def test_nc_053_07_ambiguous_results_never_resent_and_stop_the_batch(bctx):
    ctx = bctx
    ids = sorted(people(ctx, "an", "binh", "chi", "dung", "em"))
    connect(ctx["owner_client"])
    approved(ctx)
    fake = FakeBrevo([201, "drop", 500, "refuse"])
    assert run(ctx, fake) == "sent"
    rows = recipients(ctx)
    assert [rows[i]["status"] for i in ids] == ["sent", "unknown", "unknown", "failed", "skipped"]
    assert rows[ids[4]]["error_code"] == "provider_unavailable" and len(fake.requests) == 4
    # Never retried: the action is not idempotent and nothing is pending.
    assert run(ctx, FakeBrevo()) == "idle"


def test_nc_053_08_auth_failure_stops_everything(bctx):
    ctx = bctx
    people(ctx, "an", "binh")
    connect(ctx["owner_client"])
    approved(ctx)
    fake = FakeBrevo([401])
    assert run(ctx, fake) == "failed"
    action = outbound_rows(ctx)[-1]
    assert action["last_error_code"] == "auth_failed" and len(fake.requests) == 1
    assert sorted(r["status"] for r in recipients(ctx).values()) == ["failed", "skipped"]


def test_nc_053_09_crash_mid_batch_does_not_resend(bctx):
    ctx = bctx
    a, _b = sorted(people(ctx, "an", "binh"))
    connect(ctx["owner_client"])
    approved(ctx)
    channel = FakeBrevo().channel(ctx)
    # The first person was being sent when the worker died: the row stays 'sending' and is not sent again.
    original = channel._send_one
    calls = []

    def die_once(*args):
        calls.append(args[3])
        if len(calls) == 1:
            raise SystemExit("worker died")
        return original(*args)

    channel._send_one = die_once
    with pytest.raises(SystemExit):
        outbound.process_next(engine(), ctx["a"], uuid4(), {"brevo": channel})
    assert recipients(ctx)[a]["status"] == "sending"
    channel._send_one = original
    # The lease expires; the action needs the owner's reconciliation and is never claimed again.
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE outbound_actions SET lease_expires_at=now()-interval '1 second' WHERE organization_id=:o"),
                  {"o": ctx["a"]})
    assert outbound.process_next(engine(), ctx["a"], uuid4(), {"brevo": channel}) == "idle"
    assert outbound_rows(ctx)[-1]["status"] == "needs_reconciliation"


def test_nc_053_10_daily_limit_counts_people_and_connection_pinned(bctx, monkeypatch):
    ctx = bctx
    a, b, c = sorted(people(ctx, "an", "binh", "chi"))
    connect(ctx["owner_client"])
    monkeypatch.setenv("OUTBOUND_BREVO_DAILY_LIMIT", "2")
    approved(ctx, consent_ids=[a, b])
    more = prepare(ctx["admin2"], ctx, consent_ids=[c], subject="Thêm").json()
    assert decide(ctx["owner_client"], more["id"]).status_code == 409  # 2 + 1 > 2 people
    monkeypatch.setenv("OUTBOUND_BREVO_DAILY_LIMIT", "10")
    assert connect(ctx["owner_client"], sender_name="Tên mới").status_code == 201  # new connection id
    assert decide(ctx["owner_client"], more["id"]).status_code == 409  # approved for the old connection


def test_nc_053_11_recipient_rows_only_move_forward_and_admin_only(bctx):
    ctx = bctx
    people(ctx, "an")
    connect(ctx["owner_client"])
    approved(ctx)
    assert run(ctx, FakeBrevo()) == "sent"
    action = outbound_rows(ctx)[-1]["id"]
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("UPDATE bulk_email_recipients SET status='pending'"))
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("DELETE FROM bulk_email_recipients"))
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='operator' WHERE organization_id=:o AND role='admin'"), {"o": ctx["a"]})
    assert ctx["admin2"].get(f"/org/outbound/{action}/recipients").status_code == 403


def test_payload_and_config_rules():
    good = {"subject": "[QC] Ưu đãi", "body": "Nội dung", "footer": "Shop", "consent_ids": sorted([str(uuid4()), str(uuid4())]),
            "connection_id": str(uuid4())}
    assert bulk.check_payload(good)["subject"] == "[QC] Ưu đãi"
    for bad in ({"subject": "Ưu đãi"}, {"subject": "[QC] "}, {"subject": "[QC] a\nBcc: x"}, {"body": " "},
                {"consent_ids": []}, {"consent_ids": list(reversed(good["consent_ids"]))},
                {"consent_ids": [good["consent_ids"][0]] * 2}, {"consent_ids": ["x"]}, {"to": "a@b.c"}):
        with pytest.raises(ValueError):
            bulk.check_payload(good | bad)
    assert bulk.labelled("[QC]Giảm giá") == "[QC] Giảm giá" and bulk.labelled("  Giảm   giá ") == "[QC] Giảm giá"
    assert bulk.public_base_url({"ONE_PUBLIC_BASE_URL": "https://one.example.vn/"}) == "https://one.example.vn"
    for bad in ("http://one.example.vn", "https://one.example.vn/path", "https://u:p@one.example.vn", ""):
        assert bulk.public_base_url({"ONE_PUBLIC_BASE_URL": bad}) is None
    assert bulk.daily_limit({}) == 200 and bulk.daily_limit({"OUTBOUND_BREVO_DAILY_LIMIT": "99999"}) == 2000
    assert not bulk.enabled({})


def test_time_budget_marks_rest_skipped(bctx):
    ctx = bctx
    ids = sorted(people(ctx, "an", "binh", "chi"))
    connect(ctx["owner_client"])
    approved(ctx)
    ticks = iter([0, 0, 10, 1000, 1000, 1000])
    fake = FakeBrevo()
    assert run(ctx, fake, budget_seconds=50, clock=lambda: next(ticks)) == "sent"
    rows = recipients(ctx)
    assert len(fake.requests) == 2 and rows[ids[2]]["status"] == "skipped" and rows[ids[2]]["error_code"] == "time_budget"


def test_nc_053_12_review134_worker_pins_connection_and_needs_hash_key(bctx, monkeypatch):
    ctx = bctx
    people(ctx, "an")
    connect(ctx["owner_client"])
    approved(ctx)
    # Review #134 L2: no hash key -> refused before anyone is marked 'sending'.
    monkeypatch.delenv("ONE_CONTACT_HASH_KEY")
    assert not bulk.hash_key_ready()
    fake = FakeBrevo()
    assert run(ctx, fake) == "failed" and not fake.requests and not recipients(ctx)
    assert outbound_rows(ctx)[-1]["last_error_code"] == "not_connected"


def test_nc_053_13_review134_worker_refuses_changed_connection(bctx):
    ctx = bctx
    people(ctx, "an")
    connect(ctx["owner_client"])
    approved(ctx)
    # Review #134 L1: the connection is replaced after approval; the worker itself refuses.
    assert connect(ctx["owner_client"], sender_name="Tên mới").status_code == 201
    fake = FakeBrevo()
    assert run(ctx, fake) == "failed" and not fake.requests
    assert outbound_rows(ctx)[-1]["last_error_code"] == "connection_changed"


def test_nc_053_14_review134_prepare_admin_only(bctx):
    ctx = bctx
    people(ctx, "an")
    connect(ctx["owner_client"])
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='operator' WHERE organization_id=:o AND role='admin'"), {"o": ctx["a"]})
    assert prepare(ctx["admin2"], ctx).status_code == 403
