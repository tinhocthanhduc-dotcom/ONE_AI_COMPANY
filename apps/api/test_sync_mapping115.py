"""Sources made before a canonical field existed still fill it (ONE-099 phone/tax_code on a postgres_ro source)."""
from uuid import uuid4

import match_keys
import pytest
import secret_box
import sync
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_sync import runs, sync_engine, yctx  # noqa: F401  (fixtures)

ROWS = [{"external_id": "KH1", "code": "KH1", "display_name": "Công ty A", "phone": "0909000001",
         "tax_code": "0312345678"}]


@pytest.fixture
def keys(monkeypatch):
    public, private = secret_box.generate_keypair()
    monkeypatch.setenv("ONE_SECRETS_PUBLIC_KEY", public)
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", "k" * 40)
    return private


def fake_connector(source, secret):
    return sync.SourceData(source.get("verify_code"), [dict(r) for r in ROWS])


def test_nc_115_01_old_postgres_source_hashes_phone_and_tax(yctx, keys, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ONE_PG_SOURCE_HOSTS", "app-db:5432")
    r = yctx["client"].post("/org/data-sources", json={
        "kind": "postgres_ro", "entity": "customers", "name": "DB khách",
        "config": {"host": "app-db", "port": 5432, "database": "shop"}, "secret": "one_reader:Reader-pass-1234"})
    assert r.status_code == 201, r.text
    src = r.json()["id"]
    with yctx["admin"].begin() as c:  # mapping as stored before ONE-099
        c.execute(text("UPDATE data_sources SET mapping = mapping - 'phone' - 'tax_code' WHERE id=:id"), {"id": src})
    assert yctx["client"].post(f"/org/data-sources/{src}/sync").status_code == 201
    assert sync.process_due(yctx["sync"], uuid4(), {"postgres_ro": fake_connector}, keys) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        row = c.execute(text("SELECT phone_hash, tax_hash FROM biz_customers WHERE source_id=:s"), {"s": src}).one()
    assert bytes(row.phone_hash) == match_keys.digest("phone", "0909000001", yctx["a"])
    assert bytes(row.tax_hash) == match_keys.digest("tax", "0312345678", yctx["a"])


def test_nc_115_02_effective_mapping_only_for_canonical_connectors():
    old = {"external_id": "external_id", "display_name": "display_name", "code": "code"}
    assert sync.effective_mapping({"kind": "postgres_ro", "entity": "customers", "mapping": old}).keys() >= {"phone", "tax_code"}
    assert "campaign" in sync.effective_mapping({"kind": "sapo", "entity": "orders", "mapping": {"external_id": "external_id"}})
    excel = {"external_id": "Mã", "display_name": "Tên"}
    assert sync.effective_mapping({"kind": "xlsx_upload", "entity": "customers", "mapping": excel}) == excel
