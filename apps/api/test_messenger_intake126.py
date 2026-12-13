"""ONE-126: the first Messenger message of a new customer becomes an inquiry (synthetic data)."""
# ruff: noqa: F811
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import inquiries
import messenger_intake as mi
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_auth import context, sign_in  # noqa: F401
from test_inquiries098 import sales_staff
from test_ledger import as_role

PAGE = "1234567890"
PSID = "98765432101"


@pytest.fixture
def ctx(context):
    yield context
    with context["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("messenger_seen", "messenger_intake_status", "app_outbox", "collection_subjects", "case_events", "cases", "inquiries",
                      "staff_profiles", "biz_conversations"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), context)
        c.execute(text("DELETE FROM data_sources WHERE organization_id IN (:a, :b) AND entity='conversations'"), context)
        c.execute(text("""DELETE FROM audit_events WHERE organization_id IN (:a, :b)
          AND (action LIKE 'inquiry.%' OR action LIKE 'case.%')"""), context)


def source(ctx, status="active", org="a"):
    src = uuid4()
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,config,mapping,status,verify_code,
            created_by,verified_at,secret_ciphertext,secret_key_id)
          VALUES (:id,:org,'facebook_messenger','conversations','m',CAST(:cfg AS jsonb),'{}'::jsonb,:st,:code,:o,now(),
            '\\x00'::bytea,'k')"""),
                  {"id": src, "org": ctx[org], "st": status, "code": "ONE-" + uuid4().hex, "o": ctx["owner"],
                   "cfg": json.dumps({"page_id": PAGE})})
    return src


def chat(ctx, src, minutes_ago=2, page_minutes_ago=None, message="Shop còn mực 12A không? Gọi em 09xx", org="a"):
    """A conversation as the sync service writes it. Returns its Graph id."""
    external = f"t_{uuid4().hex}"
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO biz_conversations(id,organization_id,source_id,external_id,customer_ref,
            last_customer_at,last_page_at,message)
          VALUES (:id,:org,:s,:x,:psid,now() - make_interval(mins => :m),
            CASE WHEN CAST(:p AS int) IS NULL THEN NULL ELSE now() - make_interval(mins => CAST(:p AS int)) END,:msg)"""),
                  {"id": uuid4(), "org": ctx[org], "s": src, "x": external, "psid": PSID, "m": minutes_ago,
                   "p": page_minutes_ago, "msg": message})
    return external


def answer(ctx, external, minutes_ago=0, after_customer=None):
    """The Page's last message: `minutes_ago`, or `after_customer` (timedelta) after the customer's."""
    with ctx["admin"].begin() as c:
        if after_customer is not None:
            c.execute(text("UPDATE biz_conversations SET last_page_at = last_customer_at + :d WHERE external_id=:x"),
                      {"d": after_customer, "x": external})
        else:
            c.execute(text("""UPDATE biz_conversations SET last_page_at = now() - make_interval(mins => :m)
              WHERE external_id=:x"""), {"m": minutes_ago, "x": external})


def baseline(ctx, minutes_ago=30):
    """First pass: what is there now is only recorded as seen."""
    return mi.run(engine(), ctx["a"], now=datetime.now(UTC) - timedelta(minutes=minutes_ago))


def rows(ctx):
    with ctx["admin"].connect() as c:
        return c.execute(text("""SELECT i.*, k.id AS case_id, k.step_key, k.step_due_at, k.assignee_id FROM inquiries i
          LEFT JOIN cases k ON k.subject_ref = i.id::text AND k.process_key = 'inquiry'
          WHERE i.organization_id = :a ORDER BY i.received_at"""), ctx).mappings().all()


def seen(ctx):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM messenger_seen WHERE organization_id=:a"), ctx).mappings().all()


def test_nc_126_01_first_pass_only_records_what_is_there(ctx):
    src = source(ctx)
    chat(ctx, src, minutes_ago=60)
    chat(ctx, src, minutes_ago=40, page_minutes_ago=35)
    chat(ctx, src, minutes_ago=2)  # later than the pass's clock: still only the baseline
    assert baseline(ctx) == (0, 0)
    assert rows(ctx) == [] and len(seen(ctx)) == 3
    assert all(s["inquiry_id"] is None and s["ref"].startswith("fb:") for s in seen(ctx))
    assert mi.run(engine(), ctx["a"]) == (0, 0)  # still nothing: all seen


def test_nc_126_02_new_conversation_becomes_an_inquiry_once(ctx):
    src = source(ctx)
    baseline(ctx)
    staff = sales_staff(ctx)
    external = chat(ctx, src, minutes_ago=3)
    before = datetime.now(UTC)
    assert mi.run(engine(), ctx["a"]) == (1, 0)
    assert mi.run(engine(), ctx["a"]) == (0, 0)  # read again: not twice
    [r] = rows(ctx)
    assert (r["source"], r["source_detail"], r["name"], r["stage"]) == ("facebook", "Messenger", mi.NAME, "new")
    assert r["phone"] is None and r["tax_code"] is None
    assert r["need"].startswith("Shop còn mực 12A")
    assert r["ext_ref"] == mi.ref(src, external)
    # Facebook's ids never reach the inquiry.
    assert PSID not in json.dumps({k: str(v) for k, v in r.items()}) and external not in r["ext_ref"]
    # The customer's time is kept; the five minutes count from when ONE saw it (sync is late).
    assert r["received_at"] < before - timedelta(minutes=2)
    assert r["step_due_at"] >= inquiries.reply_due(before)
    assert r["assignee_id"] == ctx["viewer"] and r["step_key"] == "reply"
    assert [s["inquiry_id"] for s in seen(ctx) if s["inquiry_id"]] == [r["id"]]
    with ctx["admin"].connect() as c:
        meta = c.scalar(text("""SELECT metadata FROM audit_events WHERE organization_id=:a AND action='inquiry.create'"""),
                        ctx)
    assert meta["via"] == "messenger" and "need" not in meta and "name" not in meta
    listed = staff.get("/org/my/inquiries").json()["inquiries"]
    assert [i["id"] for i in listed] == [str(r["id"])]


def test_nc_126_03_existing_talks_and_other_sources_skipped(ctx):
    src = source(ctx)
    baseline(ctx, minutes_ago=30)
    chat(ctx, src, minutes_ago=5, page_minutes_ago=24 * 60)  # the Page talked with this person before the start
    chat(ctx, src, minutes_ago=45)  # wrote before the intake started (missed by the baseline read)
    paused = source(ctx, status="paused")
    chat(ctx, paused, minutes_ago=2)
    other = source(ctx, org="b")
    chat(ctx, other, minutes_ago=2, org="b")
    assert mi.run(engine(), ctx["a"]) == (0, 0)
    assert rows(ctx) == [] and len(seen(ctx)) == 2  # the paused source's conversation is not even looked at


def test_nc_126_04_hourly_cap_waits_for_the_next_hour(ctx, monkeypatch):
    monkeypatch.setattr(mi, "MAX_PER_HOUR", 2)
    src = source(ctx)
    baseline(ctx, minutes_ago=90)
    for m in (6, 5, 4):
        chat(ctx, src, minutes_ago=m)
    now = datetime.now(UTC)
    assert mi.run(engine(), ctx["a"], now=now) == (2, 0)
    assert mi.run(engine(), ctx["a"], now=now + timedelta(minutes=5)) == (0, 0)
    assert mi.run(engine(), ctx["a"], now=now + timedelta(minutes=61)) == (1, 0)
    assert len(rows(ctx)) == 3
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT total_created FROM messenger_intake_status WHERE organization_id=:a"), ctx) == 3


def test_nc_126_05_page_answer_marks_it_replied(ctx):
    src = source(ctx)
    baseline(ctx)
    external = chat(ctx, src, minutes_ago=3)
    assert mi.run(engine(), ctx["a"]) == (1, 0)
    answer(ctx, external, minutes_ago=1)
    assert mi.run(engine(), ctx["a"]) == (0, 1)
    [r] = rows(ctx)
    assert r["stage"] == "replied" and r["first_reply_at"] is not None and r["step_key"] == "follow"
    assert mi.run(engine(), ctx["a"]) == (0, 0)  # once
    # A Page message older than the customer's (an earlier talk) is not an answer.
    other = chat(ctx, src, minutes_ago=2)
    assert mi.run(engine(), ctx["a"]) == (1, 0)
    answer(ctx, other, minutes_ago=10)
    assert mi.run(engine(), ctx["a"]) == (0, 0)
    assert [x["stage"] for x in rows(ctx)] == ["replied", "new"]


def test_nc_126_06_staff_fill_in_the_phone(ctx):
    src = source(ctx)
    baseline(ctx)
    staff = sales_staff(ctx)
    chat(ctx, src)
    mi.run(engine(), ctx["a"])
    iid = str(rows(ctx)[0]["id"])
    for bad in ({}, {"phone": ""}, {"phone": "12"}, {"tax_code": "123"}, {"phone": "0912345678", "x": 1}):
        assert staff.post(f"/org/inquiries/{iid}/contact", json=bad).status_code == 422, bad
    r = staff.post(f"/org/inquiries/{iid}/contact", json={"phone": "0912 345 678"})
    assert r.status_code == 200 and r.json() == {"id": iid, "has_phone": True, "has_tax_code": False}
    assert staff.post(f"/org/inquiries/{iid}/contact", json={"tax_code": "0312345678"}).status_code == 200
    r = rows(ctx)[0]
    assert (r["phone"], r["tax_code"]) == ("0912345678", "0312345678")
    owner = sign_in(ctx)
    assert owner.post(f"/org/inquiries/{iid}/contact", json={"phone": "0987654321"}).status_code == 200
    assert rows(ctx)[0]["phone"] == "0987654321"
    with ctx["admin"].connect() as c:
        metas = c.execute(text("""SELECT metadata FROM audit_events WHERE organization_id=:a AND action='inquiry.contact'
          ORDER BY created_at"""), ctx).scalars().all()
    assert len(metas) == 3 and all("0912" not in json.dumps(m) and "0312" not in json.dumps(m) for m in metas)
    assert staff.post(f"/org/inquiries/{uuid4()}/contact", json={"phone": "0912345678"}).status_code == 404


def test_nc_126_07_others_and_matched_inquiries_refused(ctx):
    owner = sign_in(ctx)
    iid = owner.post("/org/inquiries", json={"name": "Anh Nam", "tax_code": "0312345678", "source": "zalo"}).json()["id"]
    staff = as_role(ctx, "operator")  # not assigned (no Sales profile: the owner got the case)
    assert staff.post(f"/org/inquiries/{iid}/contact", json={"phone": "0912345678"}).status_code == 404
    with ctx["admin"].begin() as c:
        c.execute(text("""UPDATE inquiries SET matched_at=now(), matched_by='tax_code', first_order_at=now(),
            customer_was_new=true, counted_new=false, version=version+1 WHERE id=:id"""), {"id": iid})
    owner = sign_in(ctx)
    assert owner.post(f"/org/inquiries/{iid}/contact", json={"phone": "0912345678"}).status_code == 409
    with pytest.raises(DBAPIError, match="contact is final"), ctx["admin"].begin() as c:
        c.execute(text("UPDATE inquiries SET phone='0912345678', version=version+1 WHERE id=:id"), {"id": iid})


def test_nc_126_08_discovery_and_isolation(ctx):
    assert ctx["a"] not in mi.due_organizations(engine())
    src = source(ctx, status="paused")
    assert ctx["a"] not in mi.due_organizations(engine())
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET status='active' WHERE id=:id"), {"id": src})
    assert ctx["a"] in mi.due_organizations(engine())
    baseline(ctx)
    from tenant import TenantContext, tenant_transaction
    with tenant_transaction(engine(), TenantContext(ctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM messenger_seen")) == 0
        assert c.scalar(text("SELECT count(*) FROM messenger_intake_status")) == 0
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        assert c.scalar(text("SELECT count(*) FROM messenger_intake_status")) == 1
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(text("DELETE FROM messenger_seen"))


def test_nc_126_09_only_customers_of_the_last_48_hours(ctx):
    """Review #270 L1: after the worker was stopped for days, old conversations are only recorded as seen."""
    src = source(ctx)
    baseline(ctx, minutes_ago=4 * 24 * 60)
    chat(ctx, src, minutes_ago=50 * 60)  # after the start, but more than 48 hours ago
    chat(ctx, src, minutes_ago=47 * 60)
    assert mi.run(engine(), ctx["a"]) == (1, 0)
    assert len(rows(ctx)) == 1 and len(seen(ctx)) == 2


def test_nc_126_10_automatic_reply_is_not_an_answer(ctx):
    """Review #270 L2: the Page's Instant Reply (seconds after the customer) does not close the five minutes."""
    src = source(ctx)
    baseline(ctx)
    external = chat(ctx, src, minutes_ago=3)
    answer(ctx, external, after_customer=timedelta(seconds=5))
    assert mi.run(engine(), ctx["a"]) == (1, 0)
    assert rows(ctx)[0]["stage"] == "new"
    answer(ctx, external, after_customer=timedelta(minutes=2))  # a person answered
    assert mi.run(engine(), ctx["a"]) == (0, 1)
    assert rows(ctx)[0]["stage"] == "replied"
