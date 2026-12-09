"""ONE-064: contact form privacy notice, notice versions, erasure, anti-spam (review #146 M1/M2/L1/L3)."""
# ruff: noqa: F811
import json
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import client_ip
import httpx
import one_leads
import one_leads_api
import pytest
from main import _buckets
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_auth import sign_in
from test_budget import budget_context, context  # noqa: F401
from test_ledger import lctx  # noqa: F401
from test_one_leads057 import FORM, leads, octx, submit  # noqa: F401


def encoded(form=FORM):
    return {k: quote(v) for k, v in form.items()}


def test_nc_064_01_notice_shown_versioned_and_required(octx, monkeypatch):
    page = octx["client"].get("/public/one/contact")
    assert page.status_code == 200
    for words in ("Office AI ONE", "privacy@example.invalid", "24 tháng", "rút đồng ý", "không đưa vào AI"):
        assert words in page.text, words
    assert submit(octx, encoded()).status_code == 200
    (lead,) = leads(octx)
    version, notice, consent = one_leads.form_texts()
    assert lead["form_version"] == version and version.startswith("v1-")
    with octx["admin"].connect() as c:
        saved = c.execute(text("SELECT notice, consent_text FROM one_form_versions WHERE organization_id=:a"), octx).one()
    assert saved == (notice, consent)
    # Evidence in the consent register names the version the person saw.
    owner = sign_in(octx)
    r = owner.post(f"/org/one-leads/{lead['id']}/consent")
    assert r.status_code == 200, r.text
    with octx["admin"].connect() as c:
        evidence = c.scalar(text("SELECT evidence FROM contact_consents WHERE id=:id"), {"id": r.json()["consent_id"]})
    assert version in evidence
    # A changed notice is a new version; the old words stay.
    monkeypatch.setenv("ONE_LEAD_RETENTION_MONTHS", "12")
    assert one_leads.form_texts()[0] != version
    # Without a privacy contact or retention period the form is closed.
    for name, value in (("ONE_PRIVACY_CONTACT", ""), ("ONE_PRIVACY_CONTACT", "x<script>@a.b"),
                        ("ONE_LEAD_RETENTION_MONTHS", "0"), ("ONE_LEAD_RETENTION_MONTHS", "abc")):
        monkeypatch.setenv(name, value)
        assert octx["client"].get("/public/one/contact").status_code == 404, (name, value)
        assert submit(octx, encoded()).status_code == 404, (name, value)
        monkeypatch.setenv("ONE_PRIVACY_CONTACT", "privacy@example.invalid")
        monkeypatch.setenv("ONE_LEAD_RETENTION_MONTHS", "24")
    with octx["admin"].begin() as c, pytest.raises(DBAPIError):
        c.execute(text("SET LOCAL ROLE one_app"))
        c.execute(text("SELECT set_config('app.organization_id', :a, true)"), {"a": str(octx["a"])})
        c.execute(text("UPDATE one_form_versions SET notice='x'"))


def test_nc_064_02_owner_erases_personal_fields_once(octx):
    assert submit(octx, encoded()).status_code == 200
    (lead,) = leads(octx)
    owner = sign_in(octx)
    assert owner.post(f"/org/one-leads/{lead['id']}/follow-up", json={"note": "Gọi lại 0987654321"}).status_code == 200
    r = owner.post(f"/org/one-leads/{lead['id']}/erase")
    assert r.status_code == 200, r.text
    (erased,) = leads(octx)
    assert (erased["contact"], erased["contact_name"], erased["need"], erased["note"]) == (one_leads.ERASED, "", "", "")
    assert erased["erased_at"] is not None and erased["business_name"] == lead["business_name"]
    assert owner.post(f"/org/one-leads/{lead['id']}/erase").status_code == 409
    assert owner.post(f"/org/one-leads/{lead['id']}/follow-up", json={"note": "x"}).status_code == 409
    assert owner.post(f"/org/one-leads/{lead['id']}/consent").status_code == 409
    assert owner.post(f"/org/one-leads/{lead['id']}/stage", json={"stage": "lost", "lost_reason": "Xin xóa"}).status_code == 200
    with octx["admin"].begin() as c:
        c.execute(text("SET LOCAL ROLE one_app"))
        c.execute(text("SELECT set_config('app.organization_id', :a, true)"), {"a": str(octx["a"])})
        with pytest.raises(DBAPIError, match="erased"), c.begin_nested():
            c.execute(text("UPDATE one_leads SET contact='x@y.vn' WHERE id=:id"), {"id": lead["id"]})
    # Only the owner erases; contact details never change except by erasure.
    other = owner.post("/org/one-leads", json={"business_name": "B", "contact": "b@example.invalid", "source": "other"}).json()
    from test_ledger import as_role
    admin = as_role(octx, "admin")
    assert admin.post(f"/org/one-leads/{other['id']}/erase").status_code == 403
    with octx["admin"].begin() as c:
        c.execute(text("SET LOCAL ROLE one_app"))
        c.execute(text("SELECT set_config('app.organization_id', :a, true)"), {"a": str(octx["a"])})
        with pytest.raises(DBAPIError, match="only by erasure"), c.begin_nested():
            c.execute(text("UPDATE one_leads SET contact='x@y.vn' WHERE id=:id"), {"id": other["id"]})
        with pytest.raises(DBAPIError, match="blanks every"), c.begin_nested():
            c.execute(text("""UPDATE one_leads SET erased_at=now(), erased_by=created_by, contact_name=''
              WHERE id=:id"""), {"id": other["id"]})
    with octx["admin"].connect() as c:
        audit = json.dumps([r[0] for r in c.execute(text("""SELECT metadata FROM audit_events WHERE organization_id=:a
          AND action='one_lead.erase'"""), octx)], ensure_ascii=False)
    assert "0912345678" not in audit and "Hạnh" not in audit


def test_nc_064_03_per_ip_daily_limit(octx, monkeypatch):
    monkeypatch.setattr(one_leads, "FORM_PER_IP_DAY", 3)
    for i in range(3):
        assert submit(octx, {"business_name": f"X{i}", "contact": f"a{i}@b.vn"}).status_code == 200
    r = submit(octx, {"business_name": "X9", "contact": "z@b.vn"})
    assert r.status_code == 429 and len(leads(octx)) == 3
    # Another visitor (Cloudflare's header from a trusted tunnel) still gets through.
    monkeypatch.setenv("ONE_TRUSTED_PROXIES", "testclient")
    other = octx["client"].post("/public/one/contact", content=b"business_name=Y&contact=y%40b.vn",
                                headers={"Content-Type": "application/x-www-form-urlencoded",
                                         client_ip.CF_IP_HEADER: "203.0.113.50"})
    assert other.status_code == 200 and len(leads(octx)) == 4


def test_nc_064_04_turnstile_fail_closed(octx, monkeypatch):
    monkeypatch.setenv("ONE_TURNSTILE_SITE_KEY", "0x4AAAAAAA_site")
    monkeypatch.setenv("ONE_TURNSTILE_SECRET", "s" * 30)
    page = octx["client"].get("/public/one/contact")
    assert 'data-sitekey="0x4AAAAAAA_site"' in page.text
    assert "script-src https://challenges.cloudflare.com" in page.headers["content-security-policy"]
    calls = []

    def verdict(success):
        def fake(token, ip, secret):
            calls.append((token, secret))
            return success and token == "good"
        return fake

    monkeypatch.setattr(one_leads_api, "_turnstile_ok", verdict(True))
    assert submit(octx, {"business_name": "A", "contact": "a@b.vn"}).status_code == 403
    assert submit(octx, {"business_name": "A", "contact": "a@b.vn", "cf-turnstile-response": "bad"}).status_code == 403
    assert len(leads(octx)) == 0
    assert submit(octx, {"business_name": "A", "contact": "a@b.vn", "cf-turnstile-response": "good"}).status_code == 200
    assert len(leads(octx)) == 1 and calls[-1] == ("good", "s" * 30)


def test_nc_064_05_turnstile_verify_call(monkeypatch):
    sent = {}

    class FakeClient:
        def __init__(self, response=None, error=None):
            self.response, self.error = response, error

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, data):
            sent.update(url=url, data=data)
            if self.error:
                raise self.error
            return self.response

    ok = httpx.Response(200, json={"success": True})
    monkeypatch.setattr(one_leads_api.egress, "guarded_client", lambda hosts, timeout: FakeClient(ok))
    assert one_leads_api._turnstile_ok("tok", "203.0.113.1", "sec") is True
    assert sent["url"] == one_leads_api.TURNSTILE_VERIFY and sent["data"]["secret"] == "sec"
    assert one_leads_api._turnstile_ok("", "1.1.1.1", "sec") is False
    assert one_leads_api._turnstile_ok("x" * 2049, "1.1.1.1", "sec") is False
    for response, error in ((httpx.Response(200, json={"success": False}), None), (httpx.Response(500, text="x"), None),
                            (httpx.Response(200, text="not json"), None), (None, httpx.ConnectTimeout("t"))):
        monkeypatch.setattr(one_leads_api.egress, "guarded_client", lambda hosts, timeout, r=response, e=error: FakeClient(r, e))
        assert one_leads_api._turnstile_ok("tok", "1.1.1.1", "sec") is False


def test_nc_064_06_daily_cap_holds_under_concurrency(octx, monkeypatch):
    monkeypatch.setattr(one_leads, "FORM_DAILY_CAP", 3)
    house = octx["a"]

    def post(i):
        return one_leads_api._store_form(house, {"business_name": f"C{i}", "contact": f"c{i}@b.vn"})

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(post, range(8)))
    assert results.count("ok") == 3 and len(leads(octx)) == 3


def test_nc_064_07_note_is_masked(octx):
    owner = sign_in(octx)
    lid = owner.post("/org/one-leads", json={"business_name": "N", "contact": "n@example.invalid", "source": "other",
                                             "note": "Email riêng an@example.invalid"}).json()["id"]
    assert "an@example.invalid" not in leads(octx)[0]["note"]
    assert owner.post(f"/org/one-leads/{lid}/follow-up", json={"note": "Gọi 0987654321"}).status_code == 200
    assert "0987654321" not in leads(octx)[0]["note"]


def test_cf_header_only_from_trusted_peer(monkeypatch):
    class Req:
        client = type("C", (), {"host": "10.0.0.5"})()

        def __init__(self):
            self.headers = {client_ip.CF_IP_HEADER: "203.0.113.9", client_ip.CLIENT_IP_HEADER: "198.51.100.1"}

    monkeypatch.setenv("ONE_TRUSTED_PROXIES", "")
    assert client_ip.client_ip(Req()) == "10.0.0.5"
    monkeypatch.setenv("ONE_TRUSTED_PROXIES", "10.0.0.0/8")
    assert client_ip.client_ip(Req()) == "203.0.113.9"


def test_nc_065_02_typos_do_not_use_up_the_day(octx, monkeypatch):
    """Review #150 L1: only a stored lead counts against the address's daily tries."""
    monkeypatch.setattr(one_leads, "FORM_PER_IP_DAY", 3)
    for _ in range(4):
        assert submit(octx, {"business_name": "A", "contact": "sai-email"}).status_code == 422
    _buckets.clear()  # the per-minute limit is separate; this test is about the daily tries
    for i in range(3):
        assert submit(octx, {"business_name": f"A{i}", "contact": f"a{i}@b.vn"}).status_code == 200
    assert submit(octx, {"business_name": "A9", "contact": "z@b.vn"}).status_code == 429
    assert len(leads(octx)) == 3
