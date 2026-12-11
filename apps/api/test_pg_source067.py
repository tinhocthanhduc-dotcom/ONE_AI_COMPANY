"""ONE-067 (ADR-0003 D3): read-only PostgreSQL source into the shared biz_* tables."""
import os
import socket
from datetime import UTC, datetime
from uuid import uuid4

import pg_source
import psycopg
import pytest
import secret_box
import sync
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_sync import runs, sync_engine, yctx  # noqa: F401  (fixtures)

SRC_DB = "one_pgsrc_test"
READER, WRITER, PASSWORD = "one_pgsrc_reader", "one_pgsrc_writer", "Reader-pass-1234"
SECRET = f"{READER}:{PASSWORD}"
HOST, PORT, FAKE_IP = "shop-db", 5432, "172.30.0.9"
ALLOWED = {(HOST, PORT)}

SETUP = f"""
CREATE TABLE products (code text PRIMARY KEY, name text, group_name text, sale_price bigint, phone text);
CREATE TABLE customers (code text PRIMARY KEY, name text, phone text, email text, address text);
CREATE TABLE orders (id bigint PRIMARY KEY, customer_code text, created_at timestamptz, total numeric(14,2), status text);
CREATE TABLE lines (order_id bigint, line_no int, product_code text, qty numeric(14,3), unit_price bigint, amount bigint);
CREATE TABLE stock (product_code text, warehouse text, qty numeric(14,3));
CREATE TABLE debts (number text, customer_code text, amount bigint, paid bigint, due date);
CREATE TABLE side_effects (at timestamptz DEFAULT now());
INSERT INTO products VALUES ('TD-0001', 'Mực HP 12A', 'Mực', 250000, '0909000000'), ('TD-0002', 'Máy in Canon 2900', 'Máy in', 3500000, NULL);
INSERT INTO customers VALUES ('KTD-000001', 'Công ty A', '0909111222', 'a@example.com', '1 Lê Lợi'), ('KTD-000002', 'Chị B', NULL, NULL, NULL);
INSERT INTO orders VALUES (1, 'KTD-000001', '2026-12-01 09:00+07', 3750000.00, 'DA_GIAO'), (2, 'KTD-000002', '2026-12-02 10:00+07', 250000.50, 'DA_CHOT');
INSERT INTO lines VALUES (1, 1, 'TD-0001', 1, 250000, 250000), (1, 2, 'TD-0002', 1, 3500000, 3500000);
INSERT INTO stock VALUES ('TD-0001', 'KHO-1', 12.5), ('TD-0002', 'KHO-1', 3);
INSERT INTO debts VALUES ('DB-1', 'KTD-000001', 3750000, 1000000, '2026-12-31');
CREATE SCHEMA one_export;
CREATE VIEW one_export.products AS SELECT code AS external_id, code, name, group_name AS category, sale_price AS price, phone FROM products;
CREATE VIEW one_export.customers AS SELECT code AS external_id, code, name AS display_name, phone, email, address FROM customers;
CREATE VIEW one_export.orders AS SELECT id::text AS external_id, customer_code AS customer_external_id, created_at AS ordered_at, total, status FROM orders;
CREATE VIEW one_export.order_lines AS SELECT order_id || ':' || line_no AS external_id, order_id::text AS order_external_id,
  product_code AS product_external_id, qty AS quantity, unit_price, amount AS line_total FROM lines;
CREATE VIEW one_export.inventory AS SELECT product_code || '@' || warehouse AS external_id, product_code AS product_external_id, warehouse, qty AS quantity FROM stock;
CREATE VIEW one_export.receivables AS SELECT number AS external_id, customer_code AS customer_external_id, amount, paid, due AS due_date FROM debts;
CREATE FUNCTION one_export.touch() RETURNS bigint LANGUAGE sql SECURITY DEFINER AS $$ INSERT INTO side_effects DEFAULT VALUES RETURNING 1::bigint $$;
CREATE SCHEMA evil;
CREATE VIEW evil.dummy AS SELECT 1 AS x;
GRANT USAGE ON SCHEMA one_export TO {READER}, {WRITER};
GRANT SELECT ON ALL TABLES IN SCHEMA one_export TO {READER}, {WRITER};
GRANT INSERT ON customers TO {WRITER};
CREATE SEQUENCE counter_seq;
"""


def admin_engine(db=None):
    url = make_url(os.environ["TEST_ADMIN_DATABASE_URL"])
    return create_engine(url.set(database=db) if db else url, isolation_level="AUTOCOMMIT")


@pytest.fixture(scope="module")
def source_db():
    admin = admin_engine()
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {SRC_DB}"))
        for role in (READER, WRITER):
            if not c.scalar(text("SELECT 1 FROM pg_roles WHERE rolname=:r"), {"r": role}):
                c.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD '{PASSWORD}'"))
        c.execute(text(f"CREATE DATABASE {SRC_DB}"))
    src = admin_engine(SRC_DB)
    with src.connect() as c:
        c.exec_driver_sql(SETUP)
    src.dispose()
    yield
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {SRC_DB} WITH (FORCE)"))
    admin.dispose()


def local_connect(host, address, port, database, role, password):
    """The real pg_source.connect (read-only options), pointed at the test server (review #160 L3)."""
    assert (host, address, port) == (HOST, FAKE_IP, PORT)
    url = make_url(os.environ["TEST_ADMIN_DATABASE_URL"])
    server = url.host or "localhost"
    address = socket.gethostbyname(server) if not server.startswith("/") else server
    return pg_source.connect(server, address, url.port or 5432, database, role, password)


@pytest.fixture
def connector(monkeypatch):
    monkeypatch.setenv("ONE_PG_SOURCE_SSLMODE", "prefer")  # the local test server has no TLS
    monkeypatch.setattr(pg_source, "_addresses", lambda host, port: [FAKE_IP] if host == HOST else [])
    return pg_source.make_connector(local_connect, allowed=ALLOWED, own=set())


@pytest.fixture
def keys(monkeypatch):
    public, private = secret_box.generate_keypair()
    monkeypatch.setenv("ONE_SECRETS_PUBLIC_KEY", public)
    return private


def body(entity, **extra):
    return {"kind": "postgres_ro", "entity": entity, "name": f"DB {entity}",
            "config": {"host": HOST, "port": PORT, "database": SRC_DB}, "secret": SECRET} | extra


def add(ctx, data):
    r = ctx["client"].post("/org/data-sources", json=data)
    assert r.status_code == 201, r.text
    return r.json()


def run(ctx, source, connector, private):
    assert ctx["client"].post(f"/org/data-sources/{source['id']}/sync").status_code == 201
    return sync.process_due(ctx["sync"], uuid4(), {"postgres_ro": connector}, private)


def direct(connector, entity, secret=SECRET, **config):
    cfg = {"host": HOST, "port": PORT, "database": SRC_DB} | config
    return connector({"entity": entity, "config": cfg, "verify_code": "x"}, secret)


def test_nc_067_01_source_shape(yctx, keys):  # noqa: F811
    src = add(yctx, body("products", config={"host": " Shop-DB ", "port": PORT, "database": SRC_DB}))
    assert src["config"] == {"host": HOST, "port": PORT, "database": SRC_DB} and src["has_secret"]
    assert src["mapping"] == {k: k for k in ("external_id", "name", "code", "category", "unit", "price", "cost", "status")}
    for bad in (body("search_terms"), body("reviews"), body("products", secret=None), body("products", secret="nocolon"),
                body("products", secret="Bad-Role:password1"), body("products", secret="r:short"),
                body("products", config={"host": "db", "port": 5432, "database": "x"}),
                body("products", config={"host": "localhost", "port": 5432, "database": "x"}),
                body("products", config={"host": "a/b", "port": 5432, "database": "x"}),
                body("products", config={"host": HOST, "port": 0, "database": "x"}),
                body("products", config={"host": HOST, "port": "5432", "database": "x"}),
                body("products", config={"host": HOST, "port": 5432, "database": "x; drop"}),
                body("products", config={"host": HOST, "port": 5432}),
                body("products", config={"host": HOST, "port": 5432, "database": "x", "sql": "select 1"}),
                body("products", source_ref="x"), body("products", mapping={"external_id": "a", "name": "b"})):
        assert yctx["client"].post("/org/data-sources", json=bad).status_code == 422, bad
    with yctx["admin"].begin() as c, pytest.raises(Exception, match="postgres_ro_shape"):
        c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,config,mapping,verify_code,created_by)
          VALUES (:id,:a,'postgres_ro','products','x','{}','{}',:code,:o)"""),
                  {"id": uuid4(), "a": yctx["a"], "code": "ONE-" + uuid4().hex, "o": yctx["owner"]})


def test_nc_067_02_full_sync_canonical_columns_only(yctx, keys, source_db, connector):  # noqa: F811
    sources = {e: add(yctx, body(e)) for e in pg_source.ENTITIES}
    for entity in ("products", "customers", "orders", "order_lines", "inventory", "receivables"):
        assert run(yctx, sources[entity], connector, keys) == {"succeeded": 1}, entity
    with yctx["admin"].connect() as c:
        def q(sql, entity):
            return c.execute(text(sql), {"s": sources[entity]["id"]}).all()
        assert q("SELECT external_id, code, name, category, price_minor FROM biz_products WHERE source_id=:s ORDER BY 1", "products") == [
            ("TD-0001", "TD-0001", "Mực HP 12A", "Mực", 250000), ("TD-0002", "TD-0002", "Máy in Canon 2900", "Máy in", 3500000)]
        assert q("SELECT external_id, display_name FROM biz_customers WHERE source_id=:s ORDER BY 1", "customers") == [
            ("KTD-000001", "Công ty A"), ("KTD-000002", "Chị B")]
        orders = q("""SELECT o.external_id, o.total_minor, o.status, c.code, o.ordered_at FROM biz_orders o
          LEFT JOIN biz_customers c ON c.id=o.customer_id WHERE o.source_id=:s ORDER BY 1""", "orders")
        assert [o[:4] for o in orders] == [("1", 3750000, "DA_GIAO", "KTD-000001")]
        assert orders[0][4] == datetime(2026, 12, 1, 2, 0, tzinfo=UTC)
        assert runs(yctx, sources["orders"]["id"])[-1]["skip_reasons"] == {"bad_number": 1}  # 250000.50 is not whole đồng
        assert q("""SELECT l.external_id, l.quantity, l.line_total_minor, p.code FROM biz_order_lines l
          LEFT JOIN biz_products p ON p.id=l.product_id WHERE l.source_id=:s ORDER BY 1""", "order_lines") == [
            ("1:1", 1, 250000, "TD-0001"), ("1:2", 1, 3500000, "TD-0002")]
        assert [(r[0], float(r[1])) for r in q("SELECT external_id, quantity FROM biz_inventory WHERE source_id=:s ORDER BY 1", "inventory")] == [
            ("TD-0001@KHO-1", 12.5), ("TD-0002@KHO-1", 3.0)]
        assert q("SELECT external_id, amount_minor, paid_minor, due_date::text FROM biz_receivables WHERE source_id=:s", "receivables") == [
            ("DB-1", 3750000, 1000000, "2026-12-31")]
        dump = repr(c.execute(text("""SELECT (SELECT jsonb_agg(to_jsonb(p)) FROM biz_products p WHERE organization_id=:a),
          (SELECT jsonb_agg(to_jsonb(k)) FROM biz_customers k WHERE organization_id=:a)"""), {"a": yctx["a"]}).one())
    assert "0909" not in dump and "@example" not in dump and "Lê Lợi" not in dump
    rows = direct(connector, "customers").rows
    # ONE-099: the phone is read only to be hashed by sync (never stored); email and address are never read.
    assert all(set(r) == {"external_id", "code", "display_name", "phone"} for r in rows)


def test_nc_067_03_role_checks_and_read_only(source_db, connector):
    with pytest.raises(sync.SyncFailed) as exc:
        direct(connector, "products", secret=f"{WRITER}:{PASSWORD}")
    assert exc.value.code == "role_can_write"
    boot = make_url(os.environ["TEST_ADMIN_DATABASE_URL"])
    with pytest.raises(sync.SyncFailed) as exc:
        direct(connector, "products", secret=f"{boot.username}:{boot.password}")
    assert exc.value.code == "role_too_powerful"
    # A view that writes through a SECURITY DEFINER function still runs inside a READ ONLY transaction.
    src = admin_engine(SRC_DB)
    with src.connect() as c:
        c.exec_driver_sql("DROP VIEW one_export.customers; CREATE VIEW one_export.customers AS SELECT code AS external_id, "
                          f"name AS display_name, one_export.touch() AS segment FROM customers; GRANT SELECT ON one_export.customers TO {READER}")
    try:
        with pytest.raises(sync.SyncFailed) as exc:
            direct(connector, "customers")
        assert exc.value.code == "no_access"
        with src.connect() as c:
            assert c.scalar(text("SELECT count(*) FROM side_effects")) == 0
    finally:
        with src.connect() as c:
            c.exec_driver_sql("DROP VIEW one_export.customers; CREATE VIEW one_export.customers AS SELECT code AS external_id, code, "
                              "name AS display_name, phone, email, address FROM customers; "
                              f"GRANT SELECT ON one_export.customers TO {READER}, {WRITER}")
        src.dispose()


def test_nc_067_04_errors(source_db, connector, monkeypatch):
    for secret, config, code in ((f"{READER}:wrong-password", {}, "provider_auth_failed"),
                                 (SECRET, {"database": "no_such_db_067"}, "no_database"),
                                 (SECRET, {"database": "postgres"}, "no_view")):
        with pytest.raises(sync.SyncFailed) as exc:
            direct(connector, "products", secret=secret, **config)
        assert exc.value.code == code, code
    with pytest.raises(sync.SyncFailed) as exc:
        direct(connector, "products", secret=None)
    assert exc.value.code == "secret_error"
    monkeypatch.setattr(pg_source, "MAX_ROWS", 1)
    with pytest.raises(sync.SyncFailed) as exc:
        direct(connector, "products")
    assert exc.value.code == "too_many_rows"


def test_nc_067_05_where_it_may_connect(monkeypatch):
    assert pg_source.allowlist("shop-db:5432, DB:5432,localhost:5432,x:notaport,bad host:1,y:70000,10.0.0.5:5432") == {
        ("shop-db", 5432), ("10.0.0.5", 5432)}
    assert pg_source.allowlist("") == set()
    answers = {"shop-db": ["172.30.0.9"], "loop": ["127.0.0.1"], "meta": ["169.254.169.254"], "mixed": ["172.30.0.9", "::1"],
               "ours": ["172.18.0.2"], "mapped": ["::ffff:127.0.0.1"]}
    monkeypatch.setattr(pg_source, "_addresses", lambda host, port: answers.get(host, []))
    allowed = {(h, 5432) for h in answers} | {("db", 5432), ("10.0.0.5", 5432), ("127.0.0.1", 5432), ("gone", 5432)}
    own = {"172.18.0.2"}
    assert pg_source.resolve_target("shop-db", 5432, allowed, own) == "172.30.0.9"
    assert pg_source.resolve_target("10.0.0.5", 5432, allowed, own) == "10.0.0.5"
    for host, port, code in (("shop-db", 5433, "host_not_allowed"), ("other", 5432, "host_not_allowed"),
                             ("db", 5432, "host_not_allowed"), ("127.0.0.1", 5432, "host_not_allowed"),
                             ("loop", 5432, "host_not_allowed"), ("meta", 5432, "host_not_allowed"),
                             ("mixed", 5432, "host_not_allowed"), ("ours", 5432, "host_not_allowed"),
                             ("mapped", 5432, "host_not_allowed"), ("gone", 5432, "provider_unavailable"),
                             ("a/b", 5432, "bad_config"), ("shop-db", 0, "bad_config")):
        with pytest.raises(pg_source.PgSourceError) as exc:
            pg_source.resolve_target(host, port, allowed, own)
        assert exc.value.code == code, (host, port)
    # Default: the operator allowlist comes from the sync service's environment, empty means nothing.
    monkeypatch.delenv("ONE_PG_SOURCE_HOSTS", raising=False)
    with pytest.raises(pg_source.PgSourceError) as exc:
        pg_source.resolve_target("shop-db", 5432, None, own)
    assert exc.value.code == "host_not_allowed"
    monkeypatch.setenv("ONE_PG_SOURCE_HOSTS", "shop-db:5432")
    assert pg_source.resolve_target("shop-db", 5432, None, own) == "172.30.0.9"
    # The connection is pinned to the checked address.
    seen = {}

    def fake_connect(**kwargs):
        seen.update(kwargs)
        raise psycopg.OperationalError("refused")
    monkeypatch.setattr(psycopg, "connect", fake_connect)
    with pytest.raises(sync.SyncFailed) as exc:
        pg_source.make_connector(allowed={("shop-db", 5432)}, own=set())(
            {"entity": "products", "config": {"host": "shop-db", "port": 5432, "database": "x"}, "verify_code": "x"}, SECRET)
    assert exc.value.code == "provider_unavailable"
    assert seen["hostaddr"] == "172.30.0.9" and seen["host"] == "shop-db" and "default_transaction_read_only=on" in seen["options"]
    assert "statement_timeout=30000" in seen["options"] and seen["user"] == READER


def test_nc_067_06_own_database_by_unambiguous_name(monkeypatch):
    monkeypatch.setenv("SYNC_DATABASE_URL", "postgresql+psycopg://one_sync:pw@db:5432/one_local")
    monkeypatch.delenv("SYNC_DATABASE_HOST", raising=False)
    assert pg_source.sync_database_url().host == "db"
    monkeypatch.setenv("SYNC_DATABASE_HOST", "one-db")
    url = pg_source.sync_database_url()
    assert (url.host, url.username, url.port, url.database) == ("one-db", "one_sync", 5432, "one_local")
    monkeypatch.setattr(pg_source, "_addresses", lambda host, port: {"one-db": ["172.18.0.2"]}.get(host, []))
    assert pg_source.own_database_addresses() == {"172.18.0.2"}


def _as_reader_with(admin_sql, undo_sql):
    src = admin_engine(SRC_DB)
    with src.connect() as c:
        c.exec_driver_sql(admin_sql)
    return src, undo_sql


@pytest.mark.parametrize(("grant", "undo"), [
    (f"GRANT CREATE ON SCHEMA evil TO {READER}", f"REVOKE CREATE ON SCHEMA evil FROM {READER}"),
    (f"GRANT USAGE ON SEQUENCE counter_seq TO {READER}", f"REVOKE USAGE ON SEQUENCE counter_seq FROM {READER}"),
    (f"GRANT UPDATE ON SEQUENCE counter_seq TO {READER}", f"REVOKE UPDATE ON SEQUENCE counter_seq FROM {READER}"),
    (f"GRANT pg_write_server_files TO {READER}", f"REVOKE pg_write_server_files FROM {READER}"),
    (f"GRANT pg_execute_server_program TO {READER}", f"REVOKE pg_execute_server_program FROM {READER}"),
    (f"GRANT pg_read_server_files TO {READER}", f"REVOKE pg_read_server_files FROM {READER}"),
    (f"GRANT pg_signal_backend TO {READER}", f"REVOKE pg_signal_backend FROM {READER}"),
])
def test_nc_069_01_more_write_paths_refused(source_db, connector, grant, undo):
    src, undo_sql = _as_reader_with(grant, undo)
    try:
        with pytest.raises(sync.SyncFailed) as exc:
            direct(connector, "products")
        assert exc.value.code == "role_can_write"
    finally:
        with src.connect() as c:
            c.exec_driver_sql(undo_sql)
        src.dispose()
    assert direct(connector, "products").rows


def test_nc_069_02_tls_required_off_the_docker_network(tmp_path, monkeypatch):
    route = tmp_path / "route"
    route.write_text("Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
                     "eth0\t00000000\t010012AC\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
                     "eth0\t000012AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
                     "eth1\t00001EAC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n")
    nets = pg_source.local_networks(str(route))
    assert [str(n) for n in nets] == ["172.18.0.0/16", "172.30.0.0/16"]
    monkeypatch.delenv("ONE_PG_SOURCE_SSLMODE", raising=False)
    assert pg_source.sslmode("172.30.0.9", nets) == "prefer"
    for address in ("192.168.10.50", "10.0.0.5", "203.0.113.7", "fd00::1"):
        assert pg_source.sslmode(address, nets) == "require", address
    assert pg_source.local_networks(str(tmp_path / "missing")) == []
    monkeypatch.setenv("ONE_PG_SOURCE_SSLMODE", "verify-full")
    assert pg_source.sslmode("172.30.0.9", nets) == "verify-full"
    monkeypatch.setenv("ONE_PG_SOURCE_SSLMODE", "disable")
    assert pg_source.sslmode("203.0.113.7", nets) == "require"


def test_nc_069_03_missing_role_is_an_auth_error(source_db, connector):
    with pytest.raises(sync.SyncFailed) as exc:
        direct(connector, "products", secret="no_such_role_069:whatever-123")
    assert exc.value.code == "provider_auth_failed"
