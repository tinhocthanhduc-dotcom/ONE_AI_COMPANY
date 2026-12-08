"""ONE-034 PR2: sync service role, runs, verification, secrets, egress guard, purge."""
import os
import socket
from datetime import date
from decimal import Decimal
from uuid import uuid4

import egress
import httpcore
import provision_sync
import pytest
import secret_box
import sync
from main import engine
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_data_sources import BIZ, PRODUCTS

SYNC_PASSWORD = "local_sync_only_test"
FAKE = {**PRODUCTS, "kind": "fake", "source_ref": None, "config": {}}


@pytest.fixture(scope="module")
def sync_engine():
    admin = create_engine(os.environ["TEST_ADMIN_DATABASE_URL"])
    provision_sync.provision(admin, SYNC_PASSWORD)
    admin.dispose()
    url = make_url(os.environ["TEST_ADMIN_DATABASE_URL"]).set(username="one_sync", password=SYNC_PASSWORD)
    eng = create_engine(url, hide_parameters=True)
    yield eng
    eng.dispose()


@pytest.fixture
def yctx(context, monkeypatch, sync_engine):  # noqa: F811
    monkeypatch.setenv("ONE_ALLOW_FAKE_SOURCES", "1")
    sync.FAKE_DATA.clear()
    context["sync"] = sync_engine
    context["client"] = sign_in(context)
    yield context
    sync.FAKE_DATA.clear()
    with context["admin"].begin() as c:
        for table in BIZ + ("source_files", "sync_runs", "data_sources"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a,:b)"), context)


def add_source(ctx, body=FAKE):
    r = ctx["client"].post("/org/data-sources", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def run_now(ctx, source):
    assert ctx["client"].post(f"/org/data-sources/{source['id']}/sync").status_code == 201
    return sync.process_due(ctx["sync"], uuid4())


def runs(ctx, source_id):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM sync_runs WHERE source_id=:s ORDER BY created_at"), {"s": source_id}).mappings().all()


def test_nc_034_09_provision_creates_a_restricted_role(sync_engine):
    admin = create_engine(os.environ["TEST_ADMIN_DATABASE_URL"])
    with admin.connect() as c:
        assert c.execute(text("SELECT rolsuper, rolbypassrls, rolcreaterole, rolcanlogin FROM pg_roles WHERE rolname='one_sync'")).one() == (False, False, False, True)
    assert provision_sync.provision(admin, SYNC_PASSWORD) == "updated"
    with pytest.raises(ValueError, match="12 characters"):
        provision_sync.provision(admin, "short")
    admin.dispose()
    with pytest.raises(ValueError, match="superuser"):
        provision_sync.provision(engine(), SYNC_PASSWORD)
    with sync_engine.connect() as c:
        assert c.scalar(text("SELECT current_user")) == "one_sync"
        assert not c.scalar(text("SELECT has_table_privilege('one_sync', 'users', 'SELECT')"))
        assert not c.scalar(text("SELECT has_table_privilege('one_sync', 'agents', 'SELECT')"))


def test_nc_034_10_run_writes_canonical_rows_and_counts_skips(yctx):
    source = add_source(yctx)
    sync.FAKE_DATA[source["id"]] = sync.SourceData(source["verify_code"], [
        {"Mã": "SP1", "Tên": "Mực in HP 12A", "Giá": "1.200.000 đ"},
        {"Mã": "SP2", "Tên": "Máy in", "Giá": 3500000},
        {"Mã": "SP3", "Tên": "Giấy", "Giá": "1,5"},          # bad number
        {"Mã": "SP1", "Tên": "Trùng", "Giá": "1"},           # duplicate in the same read
        {"Mã": "SP4", "Tên": "", "Giá": "1"},                # missing required name
        {"Mã": "SP5", "Tên": "Ghi chú", "Giá": None},
    ])
    assert run_now(yctx, source) == {"succeeded": 1}
    [run] = runs(yctx, source["id"])
    assert (run["status"], run["rows_received"], run["rows_written"], run["rows_skipped"]) == ("succeeded", 6, 3, 3)
    assert run["skip_reasons"] == {"bad_number": 1, "duplicate_external_id": 1, "missing_required": 1}
    with yctx["admin"].connect() as c:
        rows = dict(c.execute(text("SELECT external_id, price_minor FROM biz_products WHERE organization_id=:a"), yctx).all())
        assert rows == {"SP1": 1200000, "SP2": 3500000, "SP5": None}
        assert c.scalar(text("SELECT name FROM biz_products WHERE external_id='SP5' AND organization_id=:a"), yctx) == "Ghi chú"
        src = c.execute(text("SELECT status, verified_at, last_synced_at FROM data_sources WHERE id=:s"), {"s": source["id"]}).one()
        assert src.status == "active" and src.verified_at and src.last_synced_at
        meta = c.scalar(text("SELECT metadata FROM audit_events WHERE organization_id=:a AND action='sync.completed'"), yctx)
        assert meta["rows_written"] == 3 and "Mực" not in str(meta)
    # A second read updates in place instead of duplicating.
    sync.FAKE_DATA[source["id"]] = sync.SourceData(source["verify_code"], [{"Mã": "SP1", "Tên": "Mực in HP 12A", "Giá": "1.300.000"}])
    with yctx["admin"].begin() as c:
        c.execute(text("UPDATE sync_runs SET created_at=now() - interval '2 hours' WHERE source_id=:s"), {"s": source["id"]})
    assert run_now(yctx, source) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        assert c.execute(text("SELECT count(*), max(price_minor) FROM biz_products WHERE organization_id=:a AND external_id='SP1'"), yctx).one() == (1, 1300000)


def test_nc_034_11_wrong_or_missing_verification_code_writes_nothing(yctx):
    source = add_source(yctx)
    other = add_source(yctx, {**FAKE, "name": "Nguồn khác"})
    # A code that belongs to another source (or org) does not verify this one.
    sync.FAKE_DATA[source["id"]] = sync.SourceData(other["verify_code"], [{"Mã": "SP1", "Tên": "x", "Giá": "1"}])
    assert run_now(yctx, source) == {"failed": 1}
    assert runs(yctx, source["id"])[-1]["error_code"] == "verify_failed"
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM biz_products WHERE organization_id=:a"), yctx) == 0
        assert c.scalar(text("SELECT status FROM data_sources WHERE id=:s"), {"s": source["id"]}) == "pending_verification"
        assert c.scalar(text("SELECT count(*) FROM audit_events WHERE organization_id=:a AND action='source.verify_failed'"), yctx) == 1
    # Once active, losing the code stops the source.
    sync.FAKE_DATA[source["id"]] = sync.SourceData(source["verify_code"], [])
    assert run_now(yctx, source) == {"succeeded": 1}
    sync.FAKE_DATA[source["id"]] = sync.SourceData(None, [{"Mã": "SP1", "Tên": "x", "Giá": "1"}])
    with yctx["admin"].begin() as c:
        c.execute(text("UPDATE sync_runs SET created_at=now() - interval '2 hours' WHERE source_id=:s"), {"s": source["id"]})
    assert run_now(yctx, source) == {"failed": 1}
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM data_sources WHERE id=:s"), {"s": source["id"]}) == "failed"
        assert c.scalar(text("SELECT count(*) FROM biz_products WHERE organization_id=:a"), yctx) == 0


def test_nc_034_18_spreadsheet_held_by_another_org_fails_like_a_wrong_code(yctx):
    sheet = add_source(yctx, PRODUCTS)  # google_sheets, pending: reserves nothing
    member_b, b_source = uuid4(), uuid4()
    with yctx["admin"].begin() as c:
        c.execute(text("INSERT INTO memberships(id,organization_id,user_id,role,status) VALUES (:m,:b,:u,'owner','active')"),
                  {"m": member_b, "b": yctx["b"], "u": yctx["viewer"]})
        c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,source_ref,mapping,verify_code,created_by,
            status,verified_at) VALUES (:id,:b,'google_sheets','products','B',:ref,'{}',:code,:u,'paused',now())"""),
            {"id": b_source, "b": yctx["b"], "ref": PRODUCTS["source_ref"], "code": "ONE-" + "b" * 32, "u": yctx["viewer"]})
    try:
        read = {"google_sheets": lambda _src, _secret: sync.SourceData(sheet["verify_code"], [{"Mã": "SP1", "Tên": "x", "Giá": "1"}])}
        assert yctx["client"].post(f"/org/data-sources/{sheet['id']}/sync").status_code == 201
        assert sync.process_due(yctx["sync"], uuid4(), connectors=read) == {"failed": 1}
        assert runs(yctx, sheet["id"])[-1]["error_code"] == "verify_failed"
        with yctx["admin"].connect() as c:
            assert c.scalar(text("SELECT count(*) FROM biz_products WHERE organization_id=:a"), yctx) == 0
            assert c.execute(text("SELECT status, verified_at FROM data_sources WHERE id=:s"), {"s": sheet["id"]}).one() == (
                "pending_verification", None)
            assert c.scalar(text("SELECT count(*) FROM audit_events WHERE organization_id=:a AND action='source.verify_failed'"), yctx) == 1
        # Once the other organization lets go, the same verification binds it here.
        with yctx["admin"].begin() as c:
            c.execute(text("UPDATE data_sources SET status='deleted', deleted_at=now() WHERE id=:id"), {"id": b_source})
        assert yctx["client"].post(f"/org/data-sources/{sheet['id']}/sync").status_code == 201
        assert sync.process_due(yctx["sync"], uuid4(), connectors=read) == {"succeeded": 1}
    finally:
        with yctx["admin"].begin() as c:
            c.execute(text("DELETE FROM sync_runs WHERE source_id=:id"), {"id": b_source})
            c.execute(text("DELETE FROM data_sources WHERE id=:id"), {"id": b_source})
            c.execute(text("DELETE FROM memberships WHERE id=:m"), {"m": member_b})


def test_nc_034_12_sync_role_is_bound_by_rls_and_column_grants(yctx):
    source = add_source(yctx)
    sync.FAKE_DATA[source["id"]] = sync.SourceData(source["verify_code"], [{"Mã": "SP1", "Tên": "x", "Giá": "1"}])
    run_now(yctx, source)
    with tenant_transaction(yctx["sync"], TenantContext(yctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM biz_products")) == 0
        assert c.scalar(text("SELECT count(*) FROM data_sources")) == 0
    with yctx["sync"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM biz_products")) == 0  # no tenant set: nothing visible
    for sql in ("INSERT INTO biz_products(id,organization_id,source_id,external_id,name) VALUES (gen_random_uuid(),:a,:s,'X','x')",
                "UPDATE data_sources SET mapping='{}'", "UPDATE data_sources SET secret_ciphertext=NULL, secret_key_id=NULL",
                "UPDATE data_sources SET source_ref='x', verified_at=now()", "UPDATE data_sources SET verify_code='ONE-xxxxxxxxxxxxxxxxxxxxxxxxxxxx'",
                "INSERT INTO budget_accounts(id,organization_id,scope,scope_id,period,period_start,limit_minor) VALUES (gen_random_uuid(),:a,'org',:a,'month',now(),1)"):
        context_org = yctx["b"] if sql.startswith("INSERT INTO biz") else yctx["a"]
        with pytest.raises(DBAPIError) as exc, tenant_transaction(yctx["sync"], TenantContext(context_org)) as c:
            c.execute(text(sql), {"a": yctx["a"], "s": source["id"]})
        assert exc.value.orig.sqlstate == "42501", sql
    # Only the sync role may mark a source verified; the API role still cannot after 019.
    for col in ("verified_at", "last_synced_at", "verify_code", "source_ref"):
        with engine().connect() as c:
            assert not c.scalar(text("SELECT has_column_privilege('one_app', 'data_sources', :col, 'UPDATE')"), {"col": col}), col
    with yctx["sync"].connect() as c:
        assert c.scalar(text("SELECT has_column_privilege('one_sync', 'data_sources', 'verified_at', 'UPDATE')"))
        assert not c.scalar(text("SELECT has_column_privilege('one_sync', 'data_sources', 'source_ref', 'UPDATE')"))


def test_nc_034_13_secret_opens_only_in_sync_with_the_private_key(yctx, monkeypatch):
    public, private = secret_box.generate_keypair()
    monkeypatch.setenv("ONE_SECRETS_PUBLIC_KEY", public)
    source = add_source(yctx, {**FAKE, "secret": "api-token-xyz"})
    seen = []

    def connector(src, secret):
        seen.append(secret)
        assert "secret_ciphertext" not in src
        return sync.SourceData(src["verify_code"], [])
    assert yctx["client"].post(f"/org/data-sources/{source['id']}/sync").status_code == 201
    _wrong_public, wrong_private = secret_box.generate_keypair()
    assert sync.process_due(yctx["sync"], uuid4(), {"fake": connector}, wrong_private) == {"failed": 1}
    assert seen == [] and runs(yctx, source["id"])[-1]["error_code"] == "secret_error"
    monkeypatch.delenv("ONE_SECRETS_PRIVATE_KEY", raising=False)
    assert yctx["client"].post(f"/org/data-sources/{source['id']}/sync").status_code == 201
    assert sync.process_due(yctx["sync"], uuid4(), {"fake": connector}) == {"failed": 1}
    assert yctx["client"].post(f"/org/data-sources/{source['id']}/sync").status_code == 201
    assert sync.process_due(yctx["sync"], uuid4(), {"fake": connector}, private) == {"succeeded": 1}
    assert seen == ["api-token-xyz"]


def test_nc_034_14_lease_single_claim_and_lost_lease(yctx):
    source = add_source(yctx)
    sync.FAKE_DATA[source["id"]] = sync.SourceData(source["verify_code"], [{"Mã": "SP1", "Tên": "x", "Giá": "1"}])
    assert yctx["client"].post(f"/org/data-sources/{source['id']}/sync").status_code == 201
    first, second = uuid4(), uuid4()
    run = sync.claim(yctx["sync"], yctx["a"], source["id"], first)
    assert run and sync.claim(yctx["sync"], yctx["a"], source["id"], second) is None
    with yctx["admin"].begin() as c:
        c.execute(text("UPDATE sync_runs SET lease_expires_at=now() - interval '1 second' WHERE id=:r"), {"r": run})
    assert sync.claim(yctx["sync"], yctx["a"], source["id"], second) == run
    assert sync.execute(yctx["sync"], yctx["a"], run, first) == "lost"
    assert sync.execute(yctx["sync"], yctx["a"], run, second) == "succeeded"


def test_source_deleted_during_run_is_cancelled(yctx):
    source = add_source(yctx)
    sync.FAKE_DATA[source["id"]] = sync.SourceData(source["verify_code"], [{"Mã": "SP1", "Tên": "x", "Giá": "1"}])
    assert yctx["client"].post(f"/org/data-sources/{source['id']}/sync").status_code == 201
    worker = uuid4()
    run = sync.claim(yctx["sync"], yctx["a"], source["id"], worker)

    def connector(src, _secret):
        assert yctx["client"].delete(f"/org/data-sources/{src['id']}").status_code == 200
        return sync.SourceData(src["verify_code"], [{"Mã": "SP1", "Tên": "x", "Giá": "1"}])
    assert sync.execute(yctx["sync"], yctx["a"], run, worker, {"fake": connector}) == "cancelled"
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM biz_products WHERE organization_id=:a"), yctx) == 0


def test_schedule_queues_runs_for_active_sources_only(yctx):
    source = add_source(yctx)
    assert sync.process_due(yctx["sync"], uuid4()) == {}  # pending verification: only manual runs
    sync.FAKE_DATA[source["id"]] = sync.SourceData(source["verify_code"], [])
    run_now(yctx, source)
    assert sync.process_due(yctx["sync"], uuid4()) == {}  # ran within schedule_minutes
    with yctx["admin"].begin() as c:
        c.execute(text("UPDATE sync_runs SET created_at=now() - interval '61 minutes' WHERE source_id=:s"), {"s": source["id"]})
    assert sync.process_due(yctx["sync"], uuid4()) == {"succeeded": 1}
    assert [r["trigger"] for r in runs(yctx, source["id"])] == ["manual", "schedule"]
    with yctx["admin"].begin() as c:
        c.execute(text("UPDATE organizations SET status='suspended' WHERE id=:a"), yctx)
        c.execute(text("UPDATE sync_runs SET created_at=now() - interval '3 hours' WHERE source_id=:s"), {"s": source["id"]})
    try:
        assert sync.process_due(yctx["sync"], uuid4()) == {}
    finally:
        with yctx["admin"].begin() as c:
            c.execute(text("UPDATE organizations SET status='active' WHERE id=:a"), yctx)


def test_nc_034_15_egress_refuses_internal_destinations(monkeypatch):
    allow = {"sheets.googleapis.com"}
    for url in ("http://sheets.googleapis.com/x", "https://sheets.googleapis.com:8443/x", "https://user:pw@sheets.googleapis.com/x",
                "https://evil.example.com/x", "https://127.0.0.1/x", "https://db/x", "https://169.254.169.254/latest"):
        with pytest.raises(egress.EgressError):
            egress.check_url(url, allow)
    for host in ("db", "api", "worker", "localhost", "10.0.0.5", "::1"):
        with pytest.raises(egress.EgressError):
            egress.resolve_public(host)

    def answers(*ips):
        return lambda *_a, **_k: [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ips]
    for bad in ("127.0.0.1", "10.1.2.3", "172.20.0.4", "192.168.1.10", "169.254.169.254", "100.64.0.1", "fd00::1", "fe80::1", "::ffff:10.0.0.1"):
        monkeypatch.setattr(socket, "getaddrinfo", answers("142.250.1.1", bad))
        with pytest.raises(egress.EgressError, match="non-public"):
            egress.check_url("https://sheets.googleapis.com/v4", allow)
    monkeypatch.setattr(socket, "getaddrinfo", answers("142.250.1.1"))
    assert egress.check_url("https://sheets.googleapis.com/v4", allow) == ["142.250.1.1"]


def test_nc_034_15b_connection_is_pinned_to_the_checked_address(monkeypatch):
    calls = []
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", lambda self, host, port, **kw: calls.append((host, port)) or (_ for _ in ()).throw(httpcore.ConnectError("stop")))
    backend = egress.GuardedBackend({"sheets.googleapis.com"})
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.1.1", 443))])
    with pytest.raises(httpcore.ConnectError, match="stop"):
        backend.connect_tcp("sheets.googleapis.com", 443)
    assert calls == [("142.250.1.1", 443)]
    # DNS answer changes to an internal address at connect time: refused before any socket.
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", 443))])
    for host, port in (("sheets.googleapis.com", 443), ("db", 443), ("sheets.googleapis.com", 80)):
        with pytest.raises(httpcore.ConnectError, match="egress refused"):
            backend.connect_tcp(host, port)
    assert calls == [("142.250.1.1", 443)]
    client = egress.guarded_client({"sheets.googleapis.com"})
    assert client.follow_redirects is False and client._trust_env is False
    with pytest.raises(egress.EgressError):
        client.get("https://evil.example.com/")


def test_nc_034_16_sync_service_holds_no_model_or_github_key(monkeypatch, caplog):
    # A valid-looking URL, so the only reason main() can stop is the key check (review ONE-034 L1).
    monkeypatch.setenv("SYNC_DATABASE_URL", "postgresql+psycopg://one_sync:x@db.invalid:5432/one_local")

    def must_not_connect(*_args, **_kwargs):
        raise AssertionError("sync started despite a forbidden key")
    monkeypatch.setattr(sync, "create_engine", must_not_connect)
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEV_DISPATCH_GITHUB_TOKEN"):
        monkeypatch.setenv(name, "x")
        caplog.clear()
        assert sync.main() == 2
        assert f"{name} must not be set" in caplog.text
        monkeypatch.delenv(name)
    root = os.path.join(os.path.dirname(__file__), "..", "..")
    with open(os.path.join(root, "compose.yaml"), encoding="utf-8") as f:
        compose = f.read()
    services = {}
    current = None
    for line in compose.splitlines():
        if line.startswith("  ") and not line.startswith("   ") and line.strip().endswith(":"):
            current = line.strip()[:-1]
            services[current] = ""
        elif current:
            services[current] += line + "\n"
    assert "ONE_SECRETS_PRIVATE_KEY" in services["sync"]
    assert not any(k in services["sync"] for k in ("ANTHROPIC", "OPENAI", "GITHUB", "DATABASE_URL: ${DATABASE_URL"))
    assert all("ONE_SECRETS_PRIVATE_KEY" not in services[s] for s in services if s != "sync")


def test_nc_034_17_purge_after_30_days_keeps_other_sources_consistent(yctx):
    old = add_source(yctx, {**FAKE, "entity": "customers", "mapping": {"external_id": "Mã", "display_name": "Tên"}})
    orders = add_source(yctx, {**FAKE, "name": "Đơn", "entity": "orders", "mapping": {"external_id": "Số", "customer_external_id": "Khách",
                                                                                        "ordered_at": "Ngày", "total": "Tổng"}})
    sync.FAKE_DATA[old["id"]] = sync.SourceData(old["verify_code"], [{"Mã": "KH1", "Tên": "Khách 1"}])
    sync.FAKE_DATA[orders["id"]] = sync.SourceData(orders["verify_code"], [{"Số": "DH1", "Khách": "KH1", "Ngày": "08/12/2026", "Tổng": "500.000"}])
    run_now(yctx, old)
    run_now(yctx, orders)
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT customer_id IS NOT NULL FROM biz_orders WHERE organization_id=:a"), yctx)
    assert yctx["client"].delete(f"/org/data-sources/{old['id']}").status_code == 200
    assert sync.purge_due(yctx["sync"]) == 0  # not yet 30 days
    with yctx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET deleted_at=now() - interval '31 days' WHERE id=:s"), {"s": old["id"]})
    assert sync.purge_due(yctx["sync"]) == 1
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM biz_customers WHERE organization_id=:a"), yctx) == 0
        assert c.execute(text("SELECT external_id, customer_id FROM biz_orders WHERE organization_id=:a"), yctx).all() == [("DH1", None)]
        assert c.scalar(text("SELECT metadata->>'rows' FROM audit_events WHERE organization_id=:a AND action='sync.purged'"), yctx) == "1"


def test_parsers():
    assert sync.parse_minor("1.200.000 đ") == sync.parse_minor("1,200,000") == sync.parse_minor(1200000) == 1200000
    for bad in ("1,5", "-1", "12.34.5", "abc", True, 1.5, str(10**14)):
        with pytest.raises(ValueError):
            sync.parse_minor(bad)
    assert sync.parse_quantity("12,5") == Decimal("12.500") and sync.parse_quantity("-3", allow_negative=True) == Decimal("-3.000")
    with pytest.raises(ValueError):
        sync.parse_quantity("-3")
    with pytest.raises(ValueError):
        sync.parse_quantity("NaN")
    assert sync.parse_date("08/12/2026") == sync.parse_date("2026-12-08") == date(2026, 12, 8)
    assert sync.parse_timestamp("08/12/2026 10:30").hour == 10 and sync.parse_timestamp("2026-12-08").tzinfo is not None
    with pytest.raises(ValueError):
        sync.parse_date("12/31/2026")
