"""ONE-034 PR1: common business tables, data sources, sealed secrets (ADR-0003 D2, D3, D5)."""
import json
from uuid import uuid4

import data_sources
import pytest
import secret_box
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401  (fixture)

SHEET = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-xy"
PRODUCTS = {"kind": "google_sheets", "entity": "products", "name": "Bảng sản phẩm", "source_ref": SHEET,
            "config": {"sheet": "SanPham"}, "mapping": {"external_id": "Mã", "name": "Tên", "price": "Giá"}}
BIZ = ("source_comparisons", "biz_purchase_lines", "biz_purchase_orders", "biz_payables", "biz_service_jobs", "biz_service_lines", "biz_pl_months", "biz_ink_calls", "biz_contracts", "biz_equipment", "biz_receipts", "biz_service_tickets", "biz_quotes", "biz_conversations", "biz_reviews", "biz_post_metrics", "biz_search_terms", "biz_receivables", "biz_inventory", "biz_order_lines", "biz_orders", "biz_customers", "biz_products")


@pytest.fixture
def keys(monkeypatch):
    public, private = secret_box.generate_keypair()
    monkeypatch.setenv("ONE_SECRETS_PUBLIC_KEY", public)
    monkeypatch.delenv("ONE_SECRETS_PRIVATE_KEY", raising=False)
    return public, private


@pytest.fixture
def sctx(context, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ONE_ALLOW_FAKE_SOURCES", "1")
    yield context
    with context["admin"].begin() as c:
        for table in BIZ + ("source_files", "sync_runs", "data_sources"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a,:b)"), context)


def as_admin(ctx):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='admin' WHERE id=:id"), {"id": ctx["member_viewer"]})
    return sign_in(ctx, "viewer")


def test_nc_034_01_sealed_secret_opens_only_with_its_key_org_and_source(keys):
    public, private = keys
    org, source = uuid4(), uuid4()
    ct, kid = secret_box.seal(public, org, source, "token-123")
    assert b"token-123" not in ct and kid == secret_box.key_id(public)
    assert secret_box.open_sealed(private, ct, org, source, kid) == "token-123"
    for bad_org, bad_source in ((uuid4(), source), (org, uuid4())):
        with pytest.raises(secret_box.SecretError, match="another organization or source"):
            secret_box.open_sealed(private, ct, bad_org, bad_source, kid)
    _other_public, other_private = secret_box.generate_keypair()
    with pytest.raises(secret_box.SecretError):
        secret_box.open_sealed(other_private, ct, org, source, kid)
    tampered = bytearray(ct)
    tampered[-1] ^= 1
    with pytest.raises(secret_box.SecretError, match="cannot be opened"):
        secret_box.open_sealed(private, bytes(tampered), org, source, kid)
    for bad in ("", "x" * 4097, None):
        with pytest.raises(secret_box.SecretError):
            secret_box.seal(public, org, source, bad)
    with pytest.raises(secret_box.SecretError):
        secret_box.seal("not-base64!", org, source, "x")


def test_nc_034_02_api_seals_but_cannot_read_or_open(sctx, keys):
    client = sign_in(sctx)
    r = client.post("/org/data-sources", json={**PRODUCTS, "kind": "fake", "source_ref": None, "config": {}, "secret": "s3cret-value"})
    assert r.status_code == 201 and r.json()["has_secret"] is True
    assert "s3cret" not in r.text and "secret_ciphertext" not in r.text
    source = r.json()["id"]
    for sql in ("SELECT secret_ciphertext FROM data_sources", "SELECT * FROM data_sources"):
        with pytest.raises(DBAPIError) as exc, tenant_transaction(engine(), TenantContext(sctx["a"])) as c:
            c.execute(text(sql))
        assert exc.value.orig.sqlstate == "42501"
    with sctx["admin"].connect() as c:
        ct, kid = c.execute(text("SELECT secret_ciphertext, secret_key_id FROM data_sources WHERE id=:id"), {"id": source}).one()
        events = c.execute(text("SELECT metadata::text FROM audit_events WHERE organization_id=:a AND action LIKE 'source.%'"), sctx).scalars().all()
    assert b"s3cret-value" not in bytes(ct) and all("s3cret" not in e for e in events)
    # The API process only ever has the public key: opening needs the private one.
    with open(__import__("main").__file__, encoding="utf-8") as f:
        assert "open_sealed" not in f.read()
    assert secret_box.open_sealed(keys[1], ct, sctx["a"], source, kid) == "s3cret-value"


def test_nc_034_03_ciphertext_copied_to_another_source_is_refused(sctx, keys):
    client = sign_in(sctx)
    fake = {**PRODUCTS, "kind": "fake", "source_ref": None, "config": {}}
    first = client.post("/org/data-sources", json={**fake, "secret": "alpha"}).json()["id"]
    second = client.post("/org/data-sources", json={**fake, "name": "Khác", "secret": "beta"}).json()["id"]
    with sctx["admin"].begin() as c:
        c.execute(text("""UPDATE data_sources SET (secret_ciphertext, secret_key_id) =
          (SELECT secret_ciphertext, secret_key_id FROM data_sources WHERE id=:a) WHERE id=:b"""), {"a": first, "b": second})
        ct, kid = c.execute(text("SELECT secret_ciphertext, secret_key_id FROM data_sources WHERE id=:id"), {"id": second}).one()
    with pytest.raises(secret_box.SecretError, match="another organization or source"):
        secret_box.open_sealed(keys[1], ct, sctx["a"], second, kid)


def test_nc_034_04_spreadsheet_bound_only_after_verification(sctx):
    client = sign_in(sctx)
    r = client.post("/org/data-sources", json=PRODUCTS)
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "pending_verification" and body["verify_code"].startswith("ONE-") and len(body["verify_code"]) >= 28
    assert body["has_secret"] is False
    assert client.post("/org/data-sources", json=PRODUCTS).status_code == 409  # same sheet twice in one organization
    # one_app can neither start a source as verified nor activate one that is not verified.
    with pytest.raises(DBAPIError) as exc, tenant_transaction(engine(), TenantContext(sctx["a"])) as c:
        c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,source_ref,mapping,verify_code,created_by,
            status,verified_at) VALUES (:id,:a,'fake','products','x',NULL,'{}',:code,:u,'active',now())"""),
            {"id": uuid4(), "a": sctx["a"], "code": data_sources.new_verify_code(), "u": sctx["owner"]})
    assert exc.value.orig.sqlstate == "42501"
    # The grants themselves, so re-granting a column cannot slip by (review ONE-034 PR1/PR2 L3).
    with engine().connect() as c:
        for col in ("status", "verified_at", "last_synced_at"):
            assert not c.scalar(text("SELECT has_column_privilege('one_app', 'data_sources', :col, 'INSERT')"), {"col": col}), col
        assert c.scalar(text("SELECT has_column_privilege('one_app', 'data_sources', 'source_ref', 'INSERT')"))
    with pytest.raises(DBAPIError) as exc, tenant_transaction(engine(), TenantContext(sctx["a"])) as c:
        c.execute(text("UPDATE data_sources SET status='active' WHERE id=:id"), {"id": body["id"]})
    assert exc.value.orig.sqlstate == "23514"
    # An unverified source reserves nothing: organization B can add the same spreadsheet id and
    # gets the same answer as for any other id, so nobody can squat on it or probe for it.
    member_b, b_source = uuid4(), uuid4()
    with sctx["admin"].begin() as c:
        c.execute(text("INSERT INTO memberships(id,organization_id,user_id,role,status) VALUES (:m,:b,:u,'owner','active')"),
                  {"m": member_b, "b": sctx["b"], "u": sctx["viewer"]})
    try:
        with tenant_transaction(engine(), TenantContext(sctx["b"])) as c:
            assert c.scalar(text("SELECT count(*) FROM data_sources")) == 0
            c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,source_ref,mapping,verify_code,created_by)
              VALUES (:id,:b,'google_sheets','products','x',:ref,'{}',:code,:u)"""),
              {"id": b_source, "b": sctx["b"], "ref": SHEET, "code": data_sources.new_verify_code(), "u": sctx["viewer"]})
        # Whoever proves control of the sheet first (sync reads ONE_VERIFY) holds it; the other
        # verification then fails at the database.
        with sctx["admin"].begin() as c:
            c.execute(text("UPDATE data_sources SET verified_at=now(), status='active' WHERE id=:id"), {"id": b_source})
        with pytest.raises(DBAPIError) as exc, sctx["admin"].begin() as c:
            c.execute(text("UPDATE data_sources SET verified_at=now(), status='active' WHERE id=:id"), {"id": body["id"]})
        assert exc.value.orig.sqlstate == "23505"
    finally:
        with sctx["admin"].begin() as c:
            c.execute(text("DELETE FROM data_sources WHERE id=:id"), {"id": b_source})
            c.execute(text("DELETE FROM memberships WHERE id=:m"), {"m": member_b})
    assert client.delete(f"/org/data-sources/{body['id']}").status_code == 200
    assert client.post("/org/data-sources", json=PRODUCTS).status_code == 201  # rebinding after delete
    client.post("/auth/logout")
    admin = as_admin(sctx)
    assert admin.post("/org/data-sources", json={**PRODUCTS, "source_ref": SHEET[::-1]}).status_code == 403
    assert len(admin.get("/org/data-sources").json()) == 1
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='viewer' WHERE id=:id"), {"id": sctx["member_viewer"]})
    assert admin.get("/org/data-sources").status_code == 403


@pytest.mark.parametrize("bad", [
    {"mapping": {"external_id": "Mã"}},                                   # required field missing
    {"mapping": {"external_id": "Mã", "name": "Tên", "phone": "SĐT"}},     # no PII field exists
    {"mapping": {"external_id": "Mã", "name": "Tên\u2028x"}},             # control character in header
    {"source_ref": "short"}, {"source_ref": None},
    {"config": {"sheet": "ONE_VERIFY"}}, {"config": {}}, {"config": {"sheet": "A", "range": "A1:Z9"}},
    {"config": {"sheet": "A", "header_row": 0}},
    {"secret": "x"}, {"schedule_minutes": 5}, {"schedule_minutes": "60"}, {"action": "write"},
    {"kind": "mysql_ro"}, {"entity": "employees"}, {"name": "   "},
])
def test_nc_034_05_bad_source_refused_before_any_write(sctx, bad):
    client = sign_in(sctx)
    assert client.post("/org/data-sources", json=PRODUCTS | bad).status_code == 422
    with sctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM data_sources WHERE organization_id=:a"), sctx) == 0


@pytest.mark.parametrize("secret", ["\U0001F600" * 4096, '"' * 4096, "\\" * 4096, "a\x00b", "a\x85b"])
def test_secret_too_long_once_encoded_or_with_control_chars_is_422(sctx, keys, secret):
    client = sign_in(sctx)
    fake = {**PRODUCTS, "kind": "fake", "source_ref": None, "config": {}}
    r = client.post("/org/data-sources", json={**fake, "secret": secret})
    assert r.status_code == 422 and r.json() == {"detail": "Invalid request"}
    source = client.post("/org/data-sources", json=fake).json()["id"]
    assert client.post(f"/org/data-sources/{source}/secret", json={"secret": secret}).status_code == 422
    # The longest accepted secret still fits the stored ciphertext limit.
    widest = "\U0001F600" * 2000
    assert client.post(f"/org/data-sources/{source}/secret", json={"secret": widest}).status_code == 200
    with sctx["admin"].connect() as c:
        assert c.scalar(text("SELECT length(secret_ciphertext) FROM data_sources WHERE id=:id"), {"id": source}) <= 8192


def test_fake_kind_needs_the_switch_and_secret_needs_the_key(sctx, monkeypatch):
    client = sign_in(sctx)
    fake = {**PRODUCTS, "kind": "fake", "source_ref": None, "config": {}}
    monkeypatch.delenv("ONE_SECRETS_PUBLIC_KEY", raising=False)
    assert client.post("/org/data-sources", json={**fake, "secret": "x"}).status_code == 503
    monkeypatch.setenv("ONE_ALLOW_FAKE_SOURCES", "0")
    assert client.post("/org/data-sources", json=fake).status_code == 422
    with sctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM data_sources WHERE organization_id=:a"), sctx) == 0


def test_nc_034_06_sync_requests_are_single_and_rate_limited(sctx):
    client = sign_in(sctx)
    source = client.post("/org/data-sources", json=PRODUCTS).json()["id"]
    first = client.post(f"/org/data-sources/{source}/sync")
    assert first.status_code == 201 and first.json()["status"] == "queued"
    assert client.post(f"/org/data-sources/{source}/sync").status_code == 409
    for _ in range(data_sources.MANUAL_SYNCS_PER_HOUR - 1):
        with sctx["admin"].begin() as c:
            c.execute(text("UPDATE sync_runs SET status='succeeded' WHERE source_id=:s AND status='queued'"), {"s": source})
        assert client.post(f"/org/data-sources/{source}/sync").status_code == 201
    with sctx["admin"].begin() as c:
        c.execute(text("UPDATE sync_runs SET status='succeeded' WHERE source_id=:s AND status='queued'"), {"s": source})
    assert client.post(f"/org/data-sources/{source}/sync").status_code == 429
    assert len(client.get(f"/org/data-sources/{source}/sync-runs").json()) == data_sources.MANUAL_SYNCS_PER_HOUR
    other = uuid4()
    assert client.post(f"/org/data-sources/{other}/sync").status_code == 404
    client.delete(f"/org/data-sources/{source}")
    assert client.post(f"/org/data-sources/{source}/sync").status_code == 404
    with pytest.raises(DBAPIError) as exc, tenant_transaction(engine(), TenantContext(sctx["a"])) as c:
        c.execute(text("UPDATE sync_runs SET status='running'"))
    assert exc.value.orig.sqlstate == "42501"  # only the sync service will move runs (PR2)


def test_nc_034_07_biz_tables_are_read_only_and_tenant_isolated(sctx):
    client = sign_in(sctx)
    source = client.post("/org/data-sources", json=PRODUCTS).json()["id"]
    product, customer = uuid4(), uuid4()
    with sctx["admin"].begin() as c:
        c.execute(text("INSERT INTO biz_products(id,organization_id,source_id,external_id,name,price_minor) VALUES (:id,:a,:s,'SP1','Mực in',100000)"),
                  {"id": product, "a": sctx["a"], "s": source})
        c.execute(text("INSERT INTO biz_customers(id,organization_id,source_id,external_id,display_name) VALUES (:id,:a,:s,'KH1','Khách A')"),
                  {"id": customer, "a": sctx["a"], "s": source})
    with tenant_transaction(engine(), TenantContext(sctx["a"])) as c:
        assert c.scalar(text("SELECT count(*) FROM biz_products")) == 1
    with tenant_transaction(engine(), TenantContext(sctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM biz_products")) == 0
    for sql in ("INSERT INTO biz_products(id,organization_id,source_id,external_id,name) VALUES (gen_random_uuid(),:a,:s,'X','x')",
                "UPDATE biz_products SET price_minor=0", "DELETE FROM biz_customers"):
        with pytest.raises(DBAPIError) as exc, tenant_transaction(engine(), TenantContext(sctx["a"])) as c:
            c.execute(text(sql), {"a": sctx["a"], "s": source})
        assert exc.value.orig.sqlstate == "42501", sql
    # A row of organization B cannot point at A's source or customer (composite foreign keys).
    with pytest.raises(DBAPIError) as exc, sctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO biz_orders(id,organization_id,source_id,external_id,customer_id,ordered_at,total_minor)
          VALUES (:id,:b,:s,'DH1',:cust,now(),1)"""), {"id": uuid4(), "b": sctx["b"], "s": source, "cust": customer})
    assert exc.value.orig.sqlstate == "23503"
    columns = {r[0] for r in sctx["admin"].connect().execute(text("SELECT column_name FROM information_schema.columns WHERE table_name='biz_customers'"))}
    assert not columns & {"phone", "email", "address"}


def test_nc_034_08_delete_drops_secret_at_once(sctx, keys):
    client = sign_in(sctx)
    source = client.post("/org/data-sources", json={**PRODUCTS, "kind": "fake", "source_ref": None, "config": {}, "secret": "gone"}).json()["id"]
    assert client.post(f"/org/data-sources/{source}/secret", json={"secret": "newer"}).json()["has_secret"] is True
    assert client.delete(f"/org/data-sources/{source}").json()["status"] == "deleted"
    with sctx["admin"].connect() as c:
        row = c.execute(text("SELECT status, secret_ciphertext, secret_key_id, deleted_at FROM data_sources WHERE id=:id"), {"id": source}).one()
        actions = c.execute(text("SELECT action FROM audit_events WHERE organization_id=:a AND target_id=:s ORDER BY created_at"),
                            {"a": sctx["a"], "s": source}).scalars().all()
    assert row.status == "deleted" and row.secret_ciphertext is None and row.secret_key_id is None and row.deleted_at
    assert actions == ["source.create", "source.secret_set", "source.delete"]
    assert client.get(f"/org/data-sources/{source}").status_code == 404
    gs = client.post("/org/data-sources", json=PRODUCTS).json()["id"]
    assert client.post(f"/org/data-sources/{gs}/secret", json={"secret": "x"}).status_code == 422


def test_source_limit_per_org(sctx, monkeypatch):
    monkeypatch.setattr(data_sources, "MAX_SOURCES_PER_ORG", 2)
    client = sign_in(sctx)
    fake = {**PRODUCTS, "kind": "fake", "source_ref": None, "config": {}}
    assert [client.post("/org/data-sources", json=fake).status_code for _ in range(3)] == [201, 201, 409]


def test_one_033_low_debt_profile_size_and_separators(sctx):
    import business_profile
    import model_input
    client = sign_in(sctx)
    huge = {name: "😀" * 1000 for name in ("offerings", "target_customers")} | {"notes": "😀" * 2000}
    assert client.post("/org/business-profile", json={"document": huge}).status_code == 422
    clean, _dropped, hits = model_input.build_model_input({"note": "a\u2028b\u2029c\x0bd", "mail": "x\u200b@exa\u200bmple.invalid"})
    assert clean["note"] == "a b c d" and "example.invalid" not in json.dumps(clean) and hits == 1
    with sctx["admin"].begin() as c:
        c.execute(text("DELETE FROM business_profiles WHERE organization_id=:a"), sctx)
    assert business_profile.MAX_DOCUMENT_BYTES < 16384
