"""ONE-113: campaign code on inquiries and the read-only inquiry feed for the marketing software (synthetic data)."""
# ruff: noqa: F811
import os
import subprocess
from datetime import UTC, datetime, timedelta

import inquiries
import inquiry_feed
import main
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_first_orders099 import KEY, customer, match, order, seed

FEED_KEY = "f" * 40


@pytest.fixture
def feed(mctx, monkeypatch):
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", KEY)
    monkeypatch.setenv("INQUIRY_FEED_ORG_ID", str(mctx["a"]))
    monkeypatch.setenv("INQUIRY_FEED_KEY", FEED_KEY)
    for key in [k for k in main._buckets if k and str(k[0]).startswith("inquiry-feed")]:
        main._buckets.pop(key, None)  # each test starts with a fresh per-address allowance
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "collection_subjects", "case_events", "cases", "inquiries"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)
        c.execute(text("DELETE FROM audit_events WHERE organization_id IN (:a, :b) AND action LIKE 'inquiry_feed.%'"),
                  mctx)


def ask(ctx, **values):
    body = {"name": "Anh Tâm", "phone": "0912345678", "source": "zalo", "need": "Mực 136X, gọi 0912345678"} | values
    r = sign_in(ctx).post("/org/inquiries", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def pull(ctx, key=FEED_KEY, **params):
    headers = {} if key is None else {"Authorization": f"Bearer {key}"}
    client = ctx["client"]
    client.cookies.clear()  # the feed never uses a signed-in session
    return client.get("/feeds/inquiries", params=params, headers=headers)


def audits(ctx, action):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT metadata FROM audit_events WHERE organization_id=:a AND action=:x"),
                         {"a": ctx["a"], "x": action}).scalars().all()


def test_nc_113_01_campaign_code_normalized_and_checked():
    assert inquiries.campaign_code(" td 136x ") == "TD136X"
    assert inquiries.campaign_code("C-2611-TD0132") == "C-2611-TD0132"
    assert inquiries.campaign_code("") is None and inquiries.campaign_code(None) is None
    for bad in ("X", "-TD1", "TD_136", "TD136X!", "A" * 25, "0912345678", "0912-345-678"):
        with pytest.raises(inquiries.Invalid):
            inquiries.campaign_code(bad)


def test_nc_113_02_inquiry_keeps_the_code(feed):
    iid = ask(feed, campaign_code="td136x")
    with feed["admin"].connect() as c:
        assert c.scalar(text("SELECT campaign_code FROM inquiries WHERE id=:id"), {"id": iid}) == "TD136X"
    assert sign_in(feed).post("/org/inquiries", json={"name": "B", "phone": "0912000000", "source": "zalo",
                                                     "campaign_code": "TD 1#"}).status_code == 422
    listed = sign_in(feed).get("/org/inquiries").json()["inquiries"]
    assert [i["campaign_code"] for i in listed] == ["TD136X"]


def test_nc_113_03_db_refuses_bad_code(feed):
    iid = ask(feed)
    with pytest.raises(IntegrityError), feed["admin"].begin() as c:
        c.execute(text("UPDATE inquiries SET campaign_code='bad code', version=version+1 WHERE id=:id"), {"id": iid})


def test_nc_113_04_off_without_config(feed, monkeypatch):
    monkeypatch.delenv("INQUIRY_FEED_KEY")
    assert pull(feed).status_code == 404
    monkeypatch.setenv("INQUIRY_FEED_KEY", "short")
    assert pull(feed, key="short").status_code == 404
    monkeypatch.setenv("INQUIRY_FEED_KEY", FEED_KEY)
    monkeypatch.setenv("INQUIRY_FEED_ORG_ID", "not-a-uuid")
    assert pull(feed).status_code == 404


def test_nc_113_05_wrong_or_missing_key_refused_and_audited(feed):
    ask(feed)
    assert pull(feed, key=None).status_code == 401
    assert pull(feed, key="g" * 40).status_code == 401
    assert pull(feed, key=FEED_KEY + "x").status_code == 401
    # A signed-in owner session is not a feed key.
    owner = sign_in(feed)
    assert owner.get("/feeds/inquiries").status_code == 401
    assert len(audits(feed, "inquiry_feed.refused")) >= 1
    assert audits(feed, "inquiry_feed.read") == []


def test_nc_113_06_feed_has_no_personal_data(feed):
    ask(feed, campaign_code="TD136X", tax_code="0312345678", source_detail="Chị Hoa giới thiệu")
    r = pull(feed)
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["inquiries"]) == 1 and body["more"] is False
    row = body["inquiries"][0]
    assert set(row) == {"id", "received_at", "changed_at", "source", "campaign_code", "stage", "first_order"}
    assert row["campaign_code"] == "TD136X" and row["source"] == "zalo" and row["stage"] == "new"
    assert row["first_order"] is None
    raw = r.text
    for secret in ("0912345678", "0312345678", "Anh Tâm", "Mực 136X", "Chị Hoa"):
        assert secret not in raw
    assert audits(feed, "inquiry_feed.read") == [{"rows": 1}]


def test_nc_113_07_first_order_and_cursor(feed):
    first = ask(feed, campaign_code="TD136X")
    second = ask(feed, phone="0987654321", source="google_maps")
    s = seed(feed)
    cust = customer(feed, s)
    oid = order(feed, s, cust, datetime.now(UTC) + timedelta(hours=1), total=2_000_000)
    assert match(feed) == 1
    with feed["admin"].connect() as c:
        external = c.scalar(text("SELECT external_id FROM biz_orders WHERE id=:id"), {"id": oid})
    page = pull(feed, limit=1).json()
    assert page["more"] is True and len(page["inquiries"]) == 1
    rest = pull(feed, limit=10, **page["next"]).json()
    rows = {r["id"]: r for r in page["inquiries"] + rest["inquiries"]}
    assert set(rows) == {first, second} and rest["more"] is False
    won = rows[first]
    assert won["stage"] == "won" and won["first_order"]["external_id"] == external
    assert set(won["first_order"]) == {"external_id", "ordered_at", "source_kind", "customer_was_new"}
    assert won["first_order"]["customer_was_new"] is True and won["first_order"]["source_kind"] == "fake"
    assert rows[second]["first_order"] is None
    # Nothing new after the last cursor.
    assert pull(feed, **rest["next"]).json() == {"inquiries": [], "next": None, "more": False}


def test_nc_113_08_stage_change_reappears(feed):
    iid = ask(feed)
    last = pull(feed).json()["next"]
    assert sign_in(feed).post(f"/org/inquiries/{iid}/stage", json={"stage": "replied"}).status_code == 200
    again = pull(feed, **last).json()["inquiries"]
    assert [(r["id"], r["stage"]) for r in again] == [(iid, "replied")]


def test_nc_113_09_only_the_configured_organization(feed):
    ask(feed)
    with feed["admin"].begin() as c:  # an inquiry of organization b must never show
        c.execute(text("""INSERT INTO inquiries(id, organization_id, name, phone, source, created_by)
          SELECT gen_random_uuid(), :b, 'Khách B', '0900000000', 'zalo', user_id FROM memberships
          WHERE organization_id=:b LIMIT 1"""), feed)
    rows = pull(feed).json()["inquiries"]
    assert len(rows) == 1


def test_nc_113_10_bad_query_values(feed):
    assert pull(feed, since="yesterday").status_code == 422
    assert pull(feed, since="2026-12-11T10:00:00").status_code == 422  # no time zone
    assert pull(feed, after="x").status_code == 422
    assert pull(feed, limit=0).status_code == 422
    assert pull(feed, limit=inquiry_feed.MAX_LIMIT + 1).status_code == 422


def test_nc_113_11_config_and_key_check():
    assert inquiry_feed.config({}) is None
    org = "11111111-1111-1111-1111-111111111111"
    assert inquiry_feed.config({"INQUIRY_FEED_ORG_ID": org, "INQUIRY_FEED_KEY": "a b" * 20}) is None
    assert inquiry_feed.config({"INQUIRY_FEED_ORG_ID": org, "INQUIRY_FEED_KEY": FEED_KEY})[1] == FEED_KEY
    assert inquiry_feed.check_key(f"Bearer {FEED_KEY}", FEED_KEY)
    assert inquiry_feed.check_key(f"bearer {FEED_KEY}", FEED_KEY)
    assert not inquiry_feed.check_key(f"Basic {FEED_KEY}", FEED_KEY)
    assert not inquiry_feed.check_key("", FEED_KEY)


def test_nc_113_12_per_address_limit(feed, monkeypatch):
    monkeypatch.setattr(inquiry_feed, "PER_IP_MINUTE", 3)
    assert [pull(feed).status_code for _ in range(3)] == [200, 200, 200]
    assert pull(feed).status_code == 429
    assert pull(feed, key="g" * 40).status_code == 429  # wrong keys are counted before the key check


def test_nc_113_13_digits_only_code_refused_by_db(feed):
    iid = ask(feed)
    with pytest.raises(IntegrityError), feed["admin"].begin() as c:
        c.execute(text("UPDATE inquiries SET campaign_code='0912345678', version=version+1 WHERE id=:id"),
                  {"id": iid})
    assert sign_in(feed).post("/org/inquiries", json={"name": "B", "phone": "0912000000", "source": "zalo",
                                                     "campaign_code": "0912345678"}).status_code == 422


def test_nc_113_14_downgrade_refuses_to_drop_codes(feed):
    ask(feed, campaign_code="TD136X")
    result = subprocess.run(["alembic", "downgrade", "062_staff_accounts"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    raised = [line for line in result.stderr.splitlines() if line.startswith("sqlalchemy.exc.")]
    assert result.returncode != 0
    expected = "sqlalchemy.exc.ProgrammingError: (psycopg.errors.RaiseException) inquiry campaign codes would be lost"
    assert raised == [expected]
    with feed["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "099_platform_owner_password"
