"""ONE-052 consent register: synthetic addresses (example.invalid, fake numbers) in isolated PostgreSQL only."""
# Fixtures are imported from test_auth, so pytest arguments shadow the imports.
# ruff: noqa: F811
from datetime import date, datetime, timedelta
from uuid import uuid4

import consents
import pytest
import secret_box
from fastapi import HTTPException
from main import _buckets, engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401
from test_ledger import as_role

KEYS = secret_box.generate_keypair()
HASH_KEY = "h" * 40
TODAY = date.today().isoformat()


@pytest.fixture
def cctx(context, monkeypatch):
    monkeypatch.setenv("ONE_CHANNEL_PUBLIC_KEY", KEYS[0])
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", HASH_KEY)
    yield context
    with context["admin"].begin() as c:
        c.execute(text("DELETE FROM contact_consents WHERE organization_id IN (:a,:b)"), context)


def add(client, address="An.Nguyen@Example.invalid", channel="email", **extra):
    body = {"channel": channel, "address": address, "label": "Anh An", "source": "form", "consent_on": TODAY,
            "evidence": "Phiếu đăng ký tại cửa hàng số 15"} | extra
    return client.post("/org/consents", json=body)


def db_rows(ctx):
    with ctx["admin"].connect() as c:
        return [dict(r) for r in c.execute(text("SELECT * FROM contact_consents WHERE organization_id=:a ORDER BY created_at"), ctx).mappings()]


def test_nc_052_01_store_sealed_hashed_masked(cctx):
    client = sign_in(cctx)
    response = add(client)
    assert response.status_code == 201, response.text
    assert response.json()["address_hint"] == "a***@example.invalid"
    (row,) = db_rows(cctx)
    assert row["status"] == "granted" and row["label"] == "Anh An" and row["source"] == "form"
    # Sealed with the channel key; only the private half (worker) opens it, bound to org + consent id.
    assert secret_box.open_sealed(KEYS[1], row["address_sealed"], cctx["a"], row["id"], row["address_key_id"]) == "an.nguyen@example.invalid"
    assert bytes(row["address_hash"]) == consents.address_hash("email", "an.nguyen@example.invalid")
    assert b"example" not in bytes(row["address_hash"])
    listed = client.get("/org/consents").json()
    assert listed["counts"] == {"granted": 1}
    assert "address_sealed" not in listed["items"][0] and "address_hash" not in listed["items"][0]
    assert "an.nguyen" not in str(listed)
    # Phone numbers in any common form are the same person.
    assert add(client, "+84 912 345 678", "phone").status_code == 201
    assert add(client, "0912.345.678", "phone").status_code == 409
    assert add(client, "84912345678", "phone").status_code == 409
    assert {r["address_hint"] for r in client.get("/org/consents").json()["items"]} == {"a***@example.invalid", "091****678"}


def test_nc_052_02_one_app_cannot_read_or_rewrite_addresses(cctx):
    client = sign_in(cctx)
    consent_id = add(client).json()["id"]
    for sql, error in (
        ("SELECT address_sealed FROM contact_consents", ProgrammingError),
        ("SELECT * FROM contact_consents", ProgrammingError),
        ("UPDATE contact_consents SET evidence='x' WHERE id=:id", ProgrammingError),
        ("UPDATE contact_consents SET consent_at=now() WHERE id=:id", ProgrammingError),
        ("DELETE FROM contact_consents WHERE id=:id", ProgrammingError),
        ("UPDATE contact_consents SET label='Người khác' WHERE id=:id", DBAPIError),
        ("UPDATE contact_consents SET address_hint='x' WHERE id=:id", DBAPIError),
    ):
        with pytest.raises(error), tenant_transaction(engine(), TenantContext(cctx["a"])) as c:
            c.execute(text(sql), {"id": consent_id})
    with tenant_transaction(engine(), TenantContext(cctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM contact_consents")) == 0


def test_nc_052_03_withdrawn_is_permanent_suppression(cctx):
    client = sign_in(cctx)
    consent_id = add(client).json()["id"]
    assert client.post(f"/org/consents/{consent_id}/withdraw").status_code == 200
    assert client.post(f"/org/consents/{consent_id}/withdraw").status_code == 409
    # The same person cannot be added back, in any spelling.
    assert add(client, " AN.NGUYEN@example.INVALID ").status_code == 409
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(cctx["a"])) as c:
        c.execute(text("UPDATE contact_consents SET status='granted', status_at=NULL, status_via=NULL WHERE id=:id"), {"id": consent_id})
    (row,) = db_rows(cctx)
    assert row["status"] == "withdrawn" and row["status_via"] == "owner" and row["status_at"] is not None


def test_nc_052_04_erase_wipes_contact_keeps_suppression(cctx):
    client = sign_in(cctx)
    consent_id = add(client).json()["id"]
    admin = as_role(cctx, "admin")
    assert admin.post(f"/org/consents/{consent_id}/erase").status_code == 403
    owner = sign_in(cctx)
    assert owner.post(f"/org/consents/{consent_id}/erase").status_code == 200
    assert owner.post(f"/org/consents/{consent_id}/erase").status_code == 409
    (row,) = db_rows(cctx)
    assert row["address_sealed"] is None and row["address_key_id"] is None and row["address_hint"] == "" and row["label"] == ""
    assert row["status"] == "withdrawn" and row["erased_by"] == cctx["owner"]
    # Review #132 L1: the free-text evidence may name the person: replaced by a fixed text.
    assert row["evidence"] == consents.ERASED_EVIDENCE
    assert add(owner).status_code == 409


def test_nc_052_11_evidence_changes_only_by_erasure(cctx):
    client = sign_in(cctx)
    consent_id = add(client).json()["id"]
    for evidence in ("Sửa lại", consents.ERASED_EVIDENCE):
        with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(cctx["a"])) as c:
            c.execute(text("UPDATE contact_consents SET evidence=:e WHERE id=:id"), {"e": evidence, "id": consent_id})
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(cctx["a"])) as c:
        c.execute(text("""UPDATE contact_consents SET address_sealed=NULL, address_key_id=NULL, address_hint='', label='',
          status='withdrawn', status_at=now(), status_via='owner', evidence='Khác', erased_at=now(), erased_by=:u
          WHERE id=:id"""), {"u": cctx["owner"], "id": consent_id})


def test_nc_052_12_mac_bound_to_organization_and_vn_today(cctx, monkeypatch):
    # Review #132 L3: the same consent id under another organization gets another MAC.
    consent_id = uuid4()
    assert consents.unsubscribe_mac(cctx["a"], consent_id) != consents.unsubscribe_mac(cctx["b"], consent_id)
    assert not consents.check_unsubscribe(cctx["b"], consent_id, consents.unsubscribe_mac(cctx["a"], consent_id))
    # Review #132 L2: the consent date may be today in Vietnam even while the UTC day is still yesterday.
    import consents_api

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 9, 6, 30, tzinfo=consents.VN).astimezone(tz) if tz else datetime(2026, 12, 8, 23, 30)

    monkeypatch.setattr(consents_api, "datetime", Clock)
    assert consents_api._day(date(2026, 12, 9))
    with pytest.raises(HTTPException):
        consents_api._day(date(2026, 12, 10))


def test_nc_052_05_input_rules(cctx):
    client = sign_in(cctx)
    for body in (
        {"address": "not-an-email"}, {"address": "a..b@example.invalid"}, {"channel": "phone", "address": "0212345678"},
        {"channel": "phone", "address": "091234567"}, {"evidence": "   "},
        {"consent_on": (datetime.now(consents.VN).date() + timedelta(days=1)).isoformat()}  # VN day (API rule), {"source": "bought_list"}, {"channel": "zalo"},
    ):
        assert add(client, **body).status_code == 422, body
    assert db_rows(cctx) == []


def test_nc_052_06_roles(cctx):
    sign_in(cctx)
    operator = as_role(cctx, "operator")
    assert operator.get("/org/consents").status_code == 403
    assert add(operator).status_code == 403
    admin = as_role(cctx, "admin")
    assert add(admin).status_code == 201
    assert admin.get("/org/consents").status_code == 200


def test_nc_052_07_off_without_keys(cctx, monkeypatch):
    client = sign_in(cctx)
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", "short")
    assert add(client).status_code == 503
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", HASH_KEY)
    monkeypatch.delenv("ONE_CHANNEL_PUBLIC_KEY")
    assert add(client).status_code == 503
    assert db_rows(cctx) == []


def test_nc_052_08_import(cctx):
    client = sign_in(cctx)
    assert add(client, "c@example.invalid").status_code == 201
    rows = [{"address": "a@example.invalid", "label": "A"}, {"address": "B@example.invalid"}, {"address": "c@example.invalid"},
            {"address": "a@example.invalid"}, {"address": "khong-hop-le"}]
    response = client.post("/org/consents/import", json={"channel": "email", "source": "import", "consent_on": TODAY,
                                                        "evidence": "Danh sách đăng ký nhận tin website 2026", "rows": rows})
    assert response.status_code == 201 and response.json() == {"created": 2, "duplicates": 2, "invalid": 1}
    too_many = [{"address": f"x{i}@example.invalid"} for i in range(consents.MAX_IMPORT + 1)]
    assert client.post("/org/consents/import", json={"channel": "email", "source": "import", "consent_on": TODAY,
                                                     "evidence": "x", "rows": too_many}).status_code == 422
    assert len(db_rows(cctx)) == 3


def test_nc_052_09_one_click_unsubscribe(cctx):
    client = sign_in(cctx)
    consent_id = add(client).json()["id"]
    path = consents.unsubscribe_path(cctx["a"], consent_id)
    anon = cctx["client"]
    anon.cookies.clear()
    # A scanner that only GETs the link changes nothing.
    page = anon.get(path)
    assert page.status_code == 200 and "Hủy nhận tin" in page.text and 'method="post"' in page.text
    assert db_rows(cctx)[0]["status"] == "granted"
    done = anon.post(path, content=b"List-Unsubscribe=One-Click",
                     headers={"content-type": "application/x-www-form-urlencoded"})
    assert done.status_code == 200 and "Đã hủy nhận" in done.text
    row = db_rows(cctx)[0]
    assert row["status"] == "withdrawn" and row["status_via"] == "link"
    assert anon.post(path).status_code == 200  # idempotent
    assert "Đã hủy nhận" in anon.get(path).text


def test_nc_052_10_unsubscribe_link_cannot_be_forged(cctx):
    client = sign_in(cctx)
    consent_id = add(client).json()["id"]
    other = add(client, "z@example.invalid").json()["id"]
    good = consents.unsubscribe_path(cctx["a"], consent_id)
    mac = good.rsplit("/", 1)[1]
    anon = cctx["client"]
    anon.cookies.clear()
    for path in (f"/unsubscribe/{cctx['a']}/{other}/{mac}", f"/unsubscribe/{cctx['b']}/{consent_id}/{mac}",
                 f"/unsubscribe/{cctx['a']}/{consent_id}/{'0' * 32}", f"/unsubscribe/{cctx['a']}/{consent_id}/{mac[:-1]}"):
        assert anon.post(path).status_code == 404, path
    assert {r["status"] for r in db_rows(cctx)} == {"granted"}
    _buckets.clear()
    codes = [anon.get(f"/unsubscribe/{cctx['a']}/{consent_id}/{'0' * 32}").status_code for _ in range(35)]
    assert codes.count(404) == 30 and codes.count(429) == 5
    _buckets.clear()


def test_normalize_and_hint():
    assert consents.normalize("phone", "(+84) 98-765-4321") == "0987654321"
    assert consents.normalize("email", " Ｔest@Example.invalid ") == "test@example.invalid"
    assert consents.hint("phone", "0987654321") == "098****321"
    with pytest.raises(consents.Invalid):
        consents.normalize("phone", "+1 202 555 0100")
