"""ONE-118: quote requests and orders from the business's own website become inquiries (synthetic data)."""
# ruff: noqa: F811
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import secret_box
import web_form
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401

KEYS = secret_box.generate_keypair()
FEED = "https://shop.example.com/wp-json/thanhduc-tools/v1/one/yeu-cau"
FEED_KEY = "k" * 40
NOW = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=10)  # the database clock is later


@pytest.fixture
def wf(mctx, monkeypatch):
    monkeypatch.setenv("ONE_CHANNEL_PUBLIC_KEY", KEYS[0])
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "collection_subjects", "case_events", "cases", "inquiries", "web_form_status", "channel_connections"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)
        c.execute(text("""DELETE FROM audit_events WHERE organization_id IN (:a, :b)
          AND (action LIKE 'inquiry.%' OR action LIKE 'channel.%' OR action LIKE 'case.%')"""), mctx)


def connect(ctx, **values):
    return sign_in(ctx).post("/org/channels/web-form", json={"feed_url": FEED, "key": FEED_KEY} | values)


def item(n, **values):
    return {"id": f"q-{n}", "kind": "quote", "received_at": (NOW - timedelta(minutes=2)).isoformat(),
            "phone": "0912 345 678", "product": "Máy in HP 107a", "quantity": 2, "area": "Quận 7",
            "campaign_code": "td136x", "utm_source": "facebook", "page": "https://shop.example.com/lp/td136x/"} | values


class Site:
    def __init__(self, items=None, status=200, body=None):
        self.items, self.status, self.body, self.requests = items or [], status, body, []

    def factory(self, host):
        assert host == "shop.example.com"

        def handler(request):
            self.requests.append(request)
            if self.body is not None:
                return httpx.Response(self.status, content=self.body)
            return httpx.Response(self.status, json={"items": self.items})
        return httpx.Client(transport=httpx.MockTransport(handler))


def run(ctx, site, now=NOW):
    return web_form.pull(engine(), ctx["a"], KEYS[1], client_factory=site.factory, now=now)


def rows(ctx):
    with ctx["admin"].connect() as c:
        return c.execute(text("""SELECT i.*, k.assignee_id, k.step_due_at FROM inquiries i
          LEFT JOIN cases k ON k.subject_ref = i.id::text AND k.process_key = 'inquiry'
          WHERE i.organization_id = :a ORDER BY i.received_at, i.ext_ref"""), ctx).mappings().all()


def status(ctx):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM web_form_status WHERE organization_id=:a"), ctx).mappings().first()


def test_nc_118_01_feed_address_and_key_checked():
    assert web_form.check_feed(FEED + "/", FEED_KEY) == (FEED + "/", "shop.example.com")
    for bad in ("http://shop.example.com/x", "https://shop.example.com:8443/x", "https://u:p@shop.example.com/x",
                "https://shop.example.com/x?key=1", "https://10.0.0.5/x", "https://localhost/x", "https://db/x",
                "https://shop.example.com/x#y", "ftp://shop.example.com/"):
        with pytest.raises(web_form.ConfigError):
            web_form.check_feed(bad, FEED_KEY)
    for key in ("short", "k" * 201, "has space " + "k" * 30):
        with pytest.raises(web_form.ConfigError):
            web_form.check_feed(FEED, key)


def test_nc_118_02_owner_connects_key_sealed_never_returned(wf):
    r = connect(wf)
    assert r.status_code == 201, r.text
    assert r.json()["feed_url"] == FEED and r.json()["has_secret"] and FEED_KEY not in r.text
    assert sign_in(wf, "viewer").post("/org/channels/web-form", json={"feed_url": FEED, "key": FEED_KEY}).status_code == 403
    assert connect(wf, feed_url="http://shop.example.com/x").status_code == 422
    with wf["admin"].connect() as c:
        sealed = c.scalar(text("SELECT secret_ciphertext FROM channel_connections WHERE organization_id=:a"), wf)
    assert FEED_KEY.encode() not in bytes(sealed)
    listed = sign_in(wf).get("/org/channels").json()
    assert [(x["channel"], x["feed_url"]) for x in listed] == [("web_form", FEED)]


def test_nc_118_03_new_request_becomes_inquiry_with_case(wf):
    connect(wf)
    site = Site([item(1, name="Chị Lan 0988 111 222")])
    assert run(wf, site) == 1
    request = site.requests[0]
    assert request.headers["authorization"] == f"Bearer {FEED_KEY}" and request.headers["x-one-key"] == FEED_KEY
    assert request.url.params["since"] == (NOW - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ")
    [row] = rows(wf)
    assert row["source"] == "website" and row["ext_ref"] == "web:q-1" and row["phone"] == "0912345678"
    assert row["campaign_code"] == "TD136X" and row["received_at"] == NOW - timedelta(minutes=2)
    assert "0988" not in row["name"] and row["name"].startswith("Chị Lan")
    assert row["need"] == "Yêu cầu báo giá trên web · Máy in HP 107a × 2 · khu vực Quận 7"
    assert row["source_detail"] == "Landing · facebook · /lp/td136x/"
    assert row["assignee_id"] is not None and row["step_due_at"] is not None
    assert status(wf)["error_code"] is None and status(wf)["total_created"] == 1


def test_nc_118_04_same_request_read_again_is_recorded_once(wf):
    connect(wf)
    site = Site([item(1), item(2, kind="order", order_number="1234", order_total=1_500_000, campaign_code=None,
                              product="Mực 136X", quantity=None, area="")])
    assert run(wf, site) == 2
    assert run(wf, site, NOW + timedelta(minutes=1)) == 0
    found = rows(wf)
    assert [r["ext_ref"] for r in found] == ["web:q-1", "web:q-2"]
    assert found[1]["need"] == "Đơn đặt trên web #1234 · tổng 1.500.000đ · Mực 136X"
    assert found[1]["source_detail"] == "Đơn web · facebook · /lp/td136x/"
    assert status(wf)["total_created"] == 2 and status(wf)["last_created"] == 0


def test_nc_118_05_bad_items_skipped(wf):
    connect(wf)
    items = [item(1, phone="123", tax_code=None), item(2, id="Bad Id"), item(3, kind="refund"),
             item(4, received_at=(NOW - timedelta(days=5)).isoformat()), item(5, received_at="2026-12-12 10:00"),
             item(6, extra="x"), "x", item(7, tax_code="0312345678", phone=None, campaign_code="0912345678"),
             item(8, received_at=(NOW + timedelta(hours=2)).isoformat())]
    assert run(wf, Site(items)) == 1
    [row] = rows(wf)
    assert row["ext_ref"] == "web:q-7" and row["tax_code"] == "0312345678" and row["campaign_code"] is None


def test_nc_118_06_received_time_never_in_future(wf):
    connect(wf)
    run(wf, Site([item(1, received_at=(datetime.now(UTC) + timedelta(minutes=3)).isoformat())]),
        now=datetime.now(UTC))
    [row] = rows(wf)
    with wf["admin"].connect() as c:
        assert row["received_at"] <= c.scalar(text("SELECT now()"))


@pytest.mark.parametrize(("site", "code"), [
    (Site(status=401), "unauthorized"), (Site(status=404), "not_found"), (Site(status=500), "http_error"),
    (Site(body=b"<html>"), "bad_response"), (Site(body=json.dumps({"items": {}}).encode()), "bad_response"),
    (Site(body=b"[" + b" " * (web_form.MAX_BYTES + 10) + b"]"), "too_large"),
])
def test_nc_118_07_feed_errors_recorded_as_codes(wf, site, code):
    connect(wf)
    assert run(wf, site) == 0
    assert status(wf)["error_code"] == code and rows(wf) == []


def test_nc_118_08_ok_after_error_clears_code(wf):
    connect(wf)
    run(wf, Site(status=500))
    first = status(wf)
    assert first["ok_at"] is None
    run(wf, Site([item(1)]), NOW + timedelta(minutes=1))
    assert status(wf)["error_code"] is None and status(wf)["ok_at"] == NOW + timedelta(minutes=1)
    r = sign_in(wf).get("/org/channels/web-form/status")
    assert r.status_code == 200 and r.json()["total_created"] == 1


def test_nc_118_09_wrong_private_key_or_no_connection(wf):
    assert web_form.due_organizations(engine()) == [] or wf["a"] not in web_form.due_organizations(engine())
    assert run(wf, Site([item(1)])) == 0 and status(wf) is None
    connect(wf)
    assert wf["a"] in web_form.due_organizations(engine())
    other = secret_box.generate_keypair()[1]
    site = Site([item(1)])
    assert web_form.pull(engine(), wf["a"], other, client_factory=site.factory, now=NOW) == 0
    assert status(wf)["error_code"] == "secret_unavailable" and site.requests == []
    assert sign_in(wf).delete("/org/channels/web-form").status_code == 200
    assert wf["a"] not in web_form.due_organizations(engine())


def test_nc_118_10_audit_has_no_values(wf):
    connect(wf)
    run(wf, Site([item(1, name="Chị Lan", note="gọi 0912345678")]))
    with wf["admin"].connect() as c:
        meta = c.execute(text("""SELECT metadata FROM audit_events WHERE organization_id=:a AND action='inquiry.create'"""),
                         wf).scalars().all()
    assert meta == [{"source": "website", "via": "web_form", "kind": "quote", "has_phone": True,
                     "has_tax_code": False, "campaign_code": "TD136X", "masked_values": 1}]
    assert "0912" not in json.dumps(meta) and "Lan" not in json.dumps(meta)


def test_nc_118_11_ext_ref_immutable_and_unique(wf):
    connect(wf)
    run(wf, Site([item(1)]))
    [row] = rows(wf)
    with pytest.raises(DBAPIError), wf["admin"].begin() as c:
        c.execute(text("SET LOCAL ROLE one_app"))
        c.execute(text("SELECT set_config('app.organization_id', :a, true)"), {"a": str(wf["a"])})
        c.execute(text("UPDATE inquiries SET ext_ref='web:x', version=version+1 WHERE id=:id"), {"id": row["id"]})
    with pytest.raises(DBAPIError), wf["admin"].begin() as c:
        c.execute(text("UPDATE inquiries SET ext_ref='Bad Ref', version=version+1 WHERE id=:id"), {"id": row["id"]})


def test_nc_118_12_downgrade_refuses_to_drop_web_inquiries(wf):
    connect(wf)
    result = subprocess.run(["alembic", "downgrade", "064_connected_apps"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    raised = [line for line in result.stderr.splitlines() if line.startswith("sqlalchemy.exc.")]
    assert result.returncode != 0
    assert raised == [("sqlalchemy.exc.ProgrammingError: (psycopg.errors.RaiseException) web form inquiries or "
                       "connections would be lost")]
    with wf["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "099_platform_owner_password"


def test_nc_119_20_long_feed_read_in_part_and_hourly_cap(wf, monkeypatch):
    """Review #254 L1/L2: a feed over MAX_ITEMS is cut, not dropped; at most MAX_PER_HOUR inquiries per hour."""
    monkeypatch.setattr(web_form, "MAX_ITEMS", 5)
    monkeypatch.setattr(web_form, "MAX_PER_HOUR", 3)
    connect(wf)
    items = [item(n, received_at=(NOW - timedelta(minutes=20 - n)).isoformat()) for n in range(7)]
    assert run(wf, Site(items)) == 3
    assert [r["ext_ref"] for r in rows(wf)] == ["web:q-0", "web:q-1", "web:q-2"]  # oldest first
    assert status(wf)["error_code"] == "hourly_cap" and status(wf)["hour_created"] == 3
    assert run(wf, Site(items), NOW + timedelta(minutes=30)) == 0
    assert run(wf, Site(items), NOW + timedelta(minutes=61)) == 2  # q-3, q-4; q-5/q-6 are past MAX_ITEMS
    assert len(rows(wf)) == 5 and status(wf)["error_code"] is None and status(wf)["hour_created"] == 2


def test_nc_119_21_blocked_address_recorded(wf):
    """Review #254 L3: an address the egress guard refuses is recorded as blocked_address."""
    connect(wf)

    class Blocked(Site):
        def factory(self, host):
            def handler(request):
                raise web_form.egress.EgressError("host resolves to a non-public address")
            return httpx.Client(transport=httpx.MockTransport(handler))

    assert run(wf, Blocked()) == 0
    assert status(wf)["error_code"] == "blocked_address"

    class Refused(Site):
        def factory(self, host):
            def handler(request):
                raise httpx.ConnectError("egress refused")
            return httpx.Client(transport=httpx.MockTransport(handler))

    assert run(wf, Refused()) == 0
    assert status(wf)["error_code"] == "blocked_address"
