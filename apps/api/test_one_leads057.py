"""ONE-057 PR1: ONE's own lead funnel and public contact form (synthetic data, isolated PostgreSQL)."""
# ruff: noqa: F811
import json
from uuid import uuid4

import one_leads
import one_leads_api
import pytest
import secret_box
from main import _buckets
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401
from test_ledger import as_role, lctx  # noqa: F401

KEYS = secret_box.generate_keypair()
NAME = "Chị Hạnh Bí Mật"
FORM = {"business_name": "Nhà sách Ánh Dương", "contact_name": NAME, "contact": "+84 912 345 678",
        "industry": "Bán lẻ", "need": "Cần tự động chăm sóc khách, gọi lại 0987654321 hoặc hanh@example.invalid",
        "opt_in": "1"}


@pytest.fixture
def octx(lctx, monkeypatch):
    monkeypatch.setenv("ONE_CHANNEL_PUBLIC_KEY", KEYS[0])
    monkeypatch.setenv("ONE_CONTACT_HASH_KEY", "h" * 40)
    monkeypatch.setenv("ONE_PRIVACY_CONTACT", "privacy@example.invalid")
    monkeypatch.setenv("ONE_LEAD_RETENTION_MONTHS", "24")
    monkeypatch.delenv("ONE_TURNSTILE_SITE_KEY", raising=False)
    monkeypatch.delenv("ONE_TURNSTILE_SECRET", raising=False)
    monkeypatch.setattr(one_leads, "FORM_PER_IP_DAY", 1000)
    _buckets.clear()
    one_leads_api._daily.clear()
    yield lctx
    with lctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("one_leads", "contact_consents", "one_form_versions"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a,:b)"), lctx)


def submit(ctx, form=FORM):
    return ctx["client"].post("/public/one/contact", content="&".join(f"{k}={v}" for k, v in form.items()).encode(),
                              headers={"Content-Type": "application/x-www-form-urlencoded"})


def leads(ctx):
    with ctx["admin"].connect() as c:
        return [dict(r) for r in c.execute(text("SELECT * FROM one_leads WHERE organization_id=:a ORDER BY received_at"),
                                           ctx).mappings()]


def test_nc_057_01_public_form_stores_masked_lead(octx):
    page = octx["client"].get("/public/one/contact")
    assert page.status_code == 200 and "default-src 'none'" in page.headers["content-security-policy"]
    from urllib.parse import quote
    form = {k: quote(v) for k, v in FORM.items()}
    r = submit(octx, form)
    assert r.status_code == 200 and "Đã nhận" in r.text
    (lead,) = leads(octx)
    assert lead["source"] == "website_form" and lead["created_by"] is None and lead["stage"] == "new"
    assert (lead["contact_channel"], lead["contact"]) == ("phone", "0912345678") and lead["marketing_opt_in"] is True
    assert "0987654321" not in lead["need"] and "hanh@example.invalid" not in lead["need"] and "[REDACTED]" in lead["need"]
    # Honeypot: stored nothing, answered the same.
    assert submit(octx, form | {"website": "x"}).status_code == 200 and len(leads(octx)) == 1
    bad = submit(octx, form | {"contact": "abc"})
    assert bad.status_code == 422 and len(leads(octx)) == 1
    with octx["admin"].connect() as c:
        audit = json.dumps([r[0] for r in c.execute(text("SELECT metadata FROM audit_events WHERE organization_id=:a"), octx)],
                           ensure_ascii=False)
    assert "0912345678" not in audit and NAME not in audit and "Ánh Dương" not in audit
    # Review #146 L2: the raw form the visitor typed must not appear either.
    assert "912 345 678" not in audit and "+84" not in audit


def test_nc_057_02_form_limits(octx, monkeypatch):
    for _ in range(5):
        assert submit(octx, {"business_name": "X", "contact": "a@b.vn"}).status_code == 200
    assert submit(octx, {"business_name": "X", "contact": "a@b.vn"}).status_code == 429
    _buckets.clear()
    monkeypatch.setattr(one_leads, "FORM_DAILY_CAP", 5)
    assert submit(octx, {"business_name": "Y", "contact": "c@d.vn"}).status_code == 503
    assert len(leads(octx)) == 5
    big = octx["client"].post("/public/one/contact", content=b"business_name=" + b"x" * 9000,
                              headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert big.status_code == 413
    monkeypatch.delenv("ONE_HOUSE_ORG_ID")
    assert octx["client"].get("/public/one/contact").status_code == 404


def test_nc_057_03_only_the_one_organization_admin(octx, monkeypatch):
    owner = sign_in(octx)
    assert owner.get("/org/one-leads").status_code == 200
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(octx["b"]))
    assert owner.get("/org/one-leads").status_code == 404
    assert owner.post("/org/one-leads", json={"business_name": "A", "contact": "a@b.vn", "source": "referral"}).status_code == 404
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(octx["a"]))
    assert as_role(octx, "operator").get("/org/one-leads").status_code == 403


def test_nc_057_04_stage_moves_forward_and_is_final(octx):
    owner = sign_in(octx)
    r = owner.post("/org/one-leads", json={"business_name": "Quán cà phê Gió", "contact": "Gio@Example.invalid",
                                           "source": "referral", "need": "Hỏi giá"})
    assert r.status_code == 201, r.text
    lid = r.json()["id"]
    stage = lambda body: owner.post(f"/org/one-leads/{lid}/stage", json=body)
    assert stage({"stage": "qualified"}).status_code == 200
    assert stage({"stage": "contacted"}).status_code == 409
    assert stage({"stage": "lost"}).status_code == 422
    assert stage({"stage": "proposal", "lost_reason": "x"}).status_code == 422
    assert stage({"stage": "lost", "lost_reason": "Chưa có ngân sách"}).status_code == 200
    assert stage({"stage": "won"}).status_code == 409
    with octx["admin"].begin() as c:
        c.execute(text("SET LOCAL ROLE one_app"))
        c.execute(text("SELECT set_config('app.organization_id', :a, true)"), {"a": str(octx["a"])})
        with pytest.raises(DBAPIError, match="final"), c.begin_nested():
            c.execute(text("UPDATE one_leads SET stage='new' WHERE id=:id"), {"id": lid})
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(text("DELETE FROM one_leads WHERE id=:id"), {"id": lid})
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(text("UPDATE one_leads SET contact='x@y.vn' WHERE id=:id"), {"id": lid})
    (lead,) = leads(octx)
    assert lead["contact"] == "gio@example.invalid" and lead["lost_reason"] == "Chưa có ngân sách"


def test_nc_057_05_owner_links_won_lead_to_ledger_customer(octx):
    owner = sign_in(octx)
    lid = owner.post("/org/one-leads", json={"business_name": "Tiệm in Sao", "contact": "sao@example.invalid",
                                             "source": "event"}).json()["id"]
    customer = owner.post("/org/ledger/customers", json={"name": "Tiệm in Sao"})
    assert customer.status_code == 201, customer.text
    cid = customer.json()["id"]
    admin = as_role(octx, "admin")
    assert admin.post(f"/org/one-leads/{lid}/stage", json={"stage": "won", "ledger_customer_id": cid}).status_code == 403
    owner = sign_in(octx)
    assert owner.post(f"/org/one-leads/{lid}/stage", json={"stage": "won", "ledger_customer_id": str(uuid4())}).status_code == 422
    assert owner.post(f"/org/one-leads/{lid}/stage", json={"stage": "won", "ledger_customer_id": cid}).status_code == 200
    (lead,) = leads(octx)
    assert lead["stage"] == "won" and str(lead["ledger_customer_id"]) == cid
    data = owner.get("/org/one-leads").json()
    assert data["funnel"]["stages"]["won"] == 1 and data["funnel"]["recent"]["win_rate_percent"] == 100


def test_nc_057_06_form_opt_in_goes_to_consent_register(octx):
    assert submit(octx).status_code == 200
    assert submit(octx, {"business_name": "Không đồng ý", "contact": "no@example.invalid"}).status_code == 200
    with_opt, without = leads(octx)
    owner = sign_in(octx)
    r = owner.post(f"/org/one-leads/{with_opt['id']}/consent")
    assert r.status_code == 200, r.text
    assert owner.post(f"/org/one-leads/{with_opt['id']}/consent").status_code == 409
    assert owner.post(f"/org/one-leads/{without['id']}/consent").status_code == 409
    manual = owner.post("/org/one-leads", json={"business_name": "B", "contact": "b@example.invalid", "source": "other"}).json()
    assert owner.post(f"/org/one-leads/{manual['id']}/consent").status_code == 409
    with octx["admin"].connect() as c:
        row = c.execute(text("SELECT channel, status, source, evidence FROM contact_consents WHERE id=:id"),
                        {"id": r.json()["consent_id"]}).one()
    assert row[:3] == ("phone", "granted", "website") and "form liên hệ của ONE" in row[3]


def test_funnel_and_contact_rules():
    assert one_leads.contact("An@Example.invalid") == ("email", "an@example.invalid")
    assert one_leads.contact("0912.345.678") == ("phone", "0912345678")
    for bad in ("", "12345", "a@", None):
        with pytest.raises(one_leads.Invalid):
            one_leads.contact(bad)
    assert one_leads.clean("  a b \x00 c ", 100) == "a b c"
