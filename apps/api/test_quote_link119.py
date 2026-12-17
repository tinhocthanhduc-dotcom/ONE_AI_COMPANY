"""ONE-119: inquiry code, "create the quote in the sales software" link, quotes and orders read back by code."""
# ruff: noqa: F811
import os
import subprocess
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import data_sources
import inquiries
import pytest
import sync
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_first_orders099 import KEY, ask, customer, fctx, match, now, order, row, seed  # noqa: F401

QUOTE_PAGE = "https://ban-hang.example.invalid/bao-gia/moi"


@pytest.fixture
def qctx(fctx):
    yield fctx
    with fctx["admin"].begin() as c:
        c.execute(text("DELETE FROM biz_quotes WHERE organization_id IN (:a, :b)"), fctx)
        c.execute(text("DELETE FROM business_profiles WHERE organization_id IN (:a, :b)"), fctx)
        c.execute(text("DELETE FROM audit_events WHERE organization_id IN (:a, :b) AND action LIKE 'inquiry.%'"), fctx)


def ref_of(ctx, iid):
    return row(ctx, iid)["ref"]


def quote(ctx, s, ref, status="sent", at=None, total=2_000_000, number="BG-0001"):
    with ctx["admin"].begin() as c:
        s.conn = c
        return s.row("biz_quotes", one_ref=ref, status=status, quoted_at=at or now(), total_minor=total, number=number)


def ref_order(ctx, s, ref, cust=None, at=None, total=1_800_000, status=None):
    with ctx["admin"].begin() as c:
        s.conn = c
        return s.row("biz_orders", customer_id=cust, ordered_at=at or now(), total_minor=total, status=status,
                     extra=f'{{"one_ref": "{ref}"}}')


def link(ctx, org=None):
    with tenant_transaction(engine(), TenantContext(org or ctx["a"])) as c:
        return inquiries.link_quotes(c, org or ctx["a"])


def profile(ctx, **values):
    r = sign_in(ctx).post("/org/business-profile", json={"document": {"name": "Cửa hàng thử"} | values})
    assert r.status_code in (200, 201), r.text
    return r


def test_nc_119_01_inquiry_has_short_unique_code(qctx):
    a, b = ask(qctx), ask(qctx, phone="0912000111")
    ra, rb = ref_of(qctx, a), ref_of(qctx, b)
    assert ra == "ONE-" + a.replace("-", "")[:8].upper() and ra != rb
    assert sync.ONE_REF.fullmatch(ra)


def test_nc_119_02_quote_page_in_profile_checked_and_kept_from_models(qctx):
    assert sign_in(qctx).post("/org/business-profile", json={"document": {"quote_url": "javascript:alert(1)"}}).status_code == 422
    assert sign_in(qctx).post("/org/business-profile", json={"document": {"quote_url": QUOTE_PAGE + "?x=1"}}).status_code == 422
    profile(qctx, quote_url=QUOTE_PAGE)
    import business_profile
    with tenant_transaction(engine(), TenantContext(qctx["a"])) as c:
        assert business_profile.quote_url(c) == QUOTE_PAGE
        assert "ban-hang" not in business_profile.prompt_section(c)


def test_nc_119_03_list_gives_quote_link_with_code_not_phone(qctx):
    iid = ask(qctx, campaign_code="td136x", source="website")
    listed = sign_in(qctx).get("/org/inquiries").json()
    assert listed["quote_url"] is None and listed["inquiries"][0]["quote_link"] is None
    profile(qctx, quote_url=QUOTE_PAGE)
    listed = sign_in(qctx).get("/org/inquiries").json()
    found = listed["inquiries"][0]
    url = urlsplit(found["quote_link"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == QUOTE_PAGE
    assert parse_qs(url.query) == {"one_ref": [ref_of(qctx, iid)], "source": ["website"], "campaign": ["TD136X"]}
    assert "0912" not in found["quote_link"] and found["ref"] == ref_of(qctx, iid) and found["quote"] is None
    mine = sign_in(qctx).get("/org/my/inquiries").json()
    assert mine["quote_url"] == QUOTE_PAGE


def test_nc_119_04_sent_quote_moves_inquiry_to_quoted(qctx):
    iid = ask(qctx)
    s = seed(qctx)
    with qctx["admin"].begin() as c:
        s.conn = c
        s.source = s.add_source(qctx["owner"], entity="quotes")
    quote(qctx, s, ref_of(qctx, iid), status="draft")
    assert link(qctx) == 0 and row(qctx, iid)["stage"] == "new"
    quote(qctx, s, ref_of(qctx, iid), status="sent", number="BG-0002")
    assert link(qctx) == 1
    r = row(qctx, iid)
    assert r["stage"] == "quoted" and r["first_reply_at"] is not None and not r["no_reply"]
    assert link(qctx) == 0  # once
    found = sign_in(qctx).get("/org/inquiries").json()["inquiries"][0]
    assert found["quote"]["number"] == "BG-0002" and found["quote"]["status"] == "sent"


def test_nc_119_05_order_with_code_wins_without_hash_key(qctx, monkeypatch):
    monkeypatch.delenv("ONE_CONTACT_HASH_KEY")
    iid = ask(qctx, phone="0988777666")
    s = seed(qctx)
    cust = customer(qctx, s, name="Công ty Mới", phone="0911000000")
    ref_order(qctx, s, ref_of(qctx, iid), cust=cust, total=3_000_000)
    assert match(qctx) == 1
    r = row(qctx, iid)
    assert r["stage"] == "won" and r["matched_by"] == "ref" and r["first_order_minor"] == 3_000_000
    assert r["customer_was_new"] and r["counted_new"] and r["customer_name"] == "Công ty Mới"


def test_nc_119_06_code_beats_hash_and_old_customer_not_counted(qctx):
    iid = ask(qctx)
    s = seed(qctx)
    cust = customer(qctx, s)
    order(qctx, s, cust, now() - timedelta(days=200))  # bought before: not a new customer
    ref_order(qctx, s, ref_of(qctx, iid), cust=cust)
    assert match(qctx) == 1
    r = row(qctx, iid)
    assert r["matched_by"] == "ref" and not r["customer_was_new"] and not r["counted_new"]


def test_nc_119_07_order_with_code_but_no_customer_never_counted(qctx):
    iid = ask(qctx)
    s = seed(qctx)
    ref_order(qctx, s, ref_of(qctx, iid), cust=None)
    assert match(qctx) == 1
    r = row(qctx, iid)
    assert r["matched_by"] == "ref" and r["customer_id"] is None and not r["counted_new"]


def test_nc_119_08_cancelled_or_deleted_source_ignored(qctx):
    iid = ask(qctx)
    s = seed(qctx)
    ref_order(qctx, s, ref_of(qctx, iid), status="cancelled")
    with qctx["admin"].begin() as c:
        s.conn = c
        s.source = s.add_source(qctx["owner"], entity="quotes", status="deleted")
    quote(qctx, s, ref_of(qctx, iid))
    assert link(qctx) == 0 and match(qctx) == 0 and row(qctx, iid)["stage"] == "new"


def test_nc_119_09_mapping_and_writing_quotes():
    assert "quotes" in data_sources.ENTITIES and "one_ref" in data_sources.FIELDS["orders"][1]
    assert data_sources.POSTGRES_MAPPING["quotes"]["one_ref"] == "one_ref"
    v = sync.map_row("quotes", data_sources.POSTGRES_MAPPING["quotes"],
                     {"external_id": "7", "quoted_at": "2026-12-12 09:00", "total": 1200000, "number": "BG-7",
                      "status": "sent", "one_ref": " one-a1b2c3d4 "})
    assert v["one_ref"] == "ONE-A1B2C3D4" and v["number"] == "BG-7"
    bad = sync.map_row("orders", data_sources.POSTGRES_MAPPING["orders"],
                       {"external_id": "1", "ordered_at": "2026-12-12", "total": 1, "one_ref": "0912345678"})
    assert bad["one_ref"] is None


def test_nc_119_10_due_organizations_includes_quote_sources(qctx):
    s = seed(qctx)
    with qctx["admin"].begin() as c:
        s.conn = c
        c.execute(text("UPDATE data_sources SET status='deleted', deleted_at=now() WHERE id=:id"), {"id": s.source})
        s.add_source(qctx["owner"], entity="quotes")
    assert qctx["a"] in inquiries.due_organizations(engine())


def test_nc_119_11_downgrade_refuses_when_matched_by_code(qctx):
    iid = ask(qctx)
    s = seed(qctx)
    ref_order(qctx, s, ref_of(qctx, iid))
    match(qctx)
    result = subprocess.run(["alembic", "downgrade", "065_web_form_intake"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    raised = [line for line in result.stderr.splitlines() if line.startswith("sqlalchemy.exc.")]
    assert result.returncode != 0
    assert raised == [("sqlalchemy.exc.ProgrammingError: (psycopg.errors.RaiseException) quote sources or inquiries "
                       "matched by code would be lost")]
    with qctx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "099_platform_owner_password"


assert KEY  # the hash key fixture is shared with ONE-099
