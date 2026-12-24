"""ONE-210: the day's messages and calls as cards with the money at stake (DATA-CONTRACT §137)."""
import unicodedata
from datetime import UTC, datetime, timedelta

import draft_facts
import money_cards
import pytest
from sqlalchemy import text
from test_agent_staff139 import actx, as_role, case_for, drafts, seed, shift  # noqa: F401  (fixture)
from test_app_outbox153 import app_get, app_report, connect, octx, ready  # noqa: F401  (fixture)
from test_app_outbox195 import many, second
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)


def cards(ctx):
    r = sign_in(ctx).get("/org/money-cards")
    assert r.status_code == 200, r.text
    return r.json()


def collect(ctx):
    return next(c for c in cards(ctx)["cards"] if c["kind"] == "collect")


def sql(ctx, statement, **params):
    with ctx["admin"].begin() as c:
        c.execute(text(statement), params)


def test_nc_210_01_ready_and_by_hand_apart_and_the_button_sends_what_the_card_lists(octx):  # noqa: F811
    app = connect(octx)
    _debt, row, d1 = ready(octx)
    second(octx)  # its customer has no code in the app
    c = collect(octx)
    assert c["items"] == [{"id": str(d1["id"]), "case_id": str(row["id"]), "title": row["title"], "body": d1["body"],
                           "amount_minor": 1_000_000}]
    assert (c["ready"], c["amount_minor"], c["hand"], c["hand_minor"]) == (1, 1_000_000, 1, 1_000_000)
    assert (c["stale"], c["paused"], c["changed"], c["with_app"]) == (False, False, 0, 0)
    assert many(octx, [i["id"] for i in c["items"]]).json() == {"queued": 1, "skipped": {}}
    c = collect(octx)
    assert (c["ready"], c["with_app"], c["hand"]) == (0, 1, 1)
    [item] = app_get(octx, app["key"]).json()["items"]
    assert app_report(octx, app["key"], item["id"], "no_chat").status_code == 200
    c = collect(octx)  # came back: by hand, not offered to the app again
    assert (c["ready"], c["with_app"], c["hand"]) == (0, 0, 2)


def test_nc_210_02_no_button_without_an_app_or_when_the_kind_is_paused(octx):  # noqa: F811
    ready(octx)
    body = cards(octx)
    assert body["can_send"] is False
    assert (body["cards"][0]["ready"], body["cards"][0]["hand"]) == (0, 1)


def test_nc_210_03_paused_kind_is_by_hand(octx):  # noqa: F811
    connect(octx)
    ready(octx)
    assert collect(octx)["ready"] == 1
    sql(octx, """INSERT INTO send_switches(organization_id, kind, enabled, changed_by)
      VALUES (:a, 'debt_reminder', false, :o)""", a=octx["a"], o=octx["owner"])
    try:
        c = collect(octx)
        assert (c["paused"], c["ready"], c["hand"]) == (True, 0, 1)
    finally:
        sql(octx, "DELETE FROM send_switches WHERE organization_id=:a", a=octx["a"])


def test_nc_210_04_a_debt_partly_or_fully_paid_is_not_sent_with_the_old_amount(octx):  # noqa: F811
    connect(octx)
    debt, _row, _d = ready(octx)
    for paid in (700_000, 1_500_000):
        sql(octx, "UPDATE biz_receivables SET paid_minor=:p WHERE id=:d", p=paid, d=debt)
        c = collect(octx)
        assert (c["ready"], c["changed"], c["amount_minor"]) == (0, 1, 0), paid


def test_nc_210_05_figures_older_than_a_day_are_marked_stale(octx):  # noqa: F811
    connect(octx)
    debt, _row, _d = ready(octx)
    source = "UPDATE data_sources SET last_synced_at=:t WHERE id=(SELECT source_id FROM biz_receivables WHERE id=:d)"
    sql(octx, source, t=datetime.now(UTC) - timedelta(hours=23), d=debt)
    assert collect(octx)["stale"] is False
    sql(octx, source, t=datetime.now(UTC) - timedelta(hours=25), d=debt)
    c = collect(octx)
    assert c["stale"] is True and c["synced_at"] is not None
    sql(octx, source, t=None, d=debt)
    c = collect(octx)
    assert c["stale"] is True and c["synced_at"] is None


def test_nc_210_06_calls_on_the_owner_with_the_debt(octx):  # noqa: F811
    _debt, row, _d = ready(octx)
    shift(octx, row["id"], step_key="call", step_started_at=datetime.now(UTC), assignee_type="user",
          assignee_id=octx["owner"])
    [c] = cards(octx)["cards"]
    assert (c["kind"], c["amount_minor"], c["stale"]) == ("calls", 1_000_000, False)
    assert c["items"][0]["case_id"] == str(row["id"]) and c["items"][0]["debt"] is True


def test_nc_210_07_owner_only_and_tenant_isolated(octx):  # noqa: F811
    connect(octx)
    ready(octx)
    for role in ("admin", "operator", "viewer"):
        assert as_role(octx, role).get("/org/money-cards").status_code == 403, role
    from main import engine
    from tenant import TenantContext, tenant_transaction
    with tenant_transaction(engine(), TenantContext(octx["b"])) as c:
        assert money_cards.build(c, octx["owner"])["cards"] == []


def test_nc_210_08_amount_is_matched_whole():
    assert draft_facts.says("khoản công nợ 1.000.000 đ đến hạn", 1_000_000)
    assert not draft_facts.says("khoản công nợ 11.000.000 đ", 1_000_000)
    assert not draft_facts.says("khoản công nợ 51.000.000 đ", 1_000_000)


def test_nc_210_09_buy_again_shows_the_latest_order(octx):  # noqa: F811
    from uuid import uuid4

    from test_biz_metrics import Seed
    now = datetime.now(UTC)
    with octx["admin"].begin() as c:
        s = Seed(c, octx["a"], octx["owner"], synced=now)
        cust = s.row("biz_customers", display_name="Khách Mua Lại")
        s.row("biz_orders", customer_id=cust, ordered_at=now - timedelta(days=60), status="done", total_minor=900_000)
        s.row("biz_orders", customer_id=cust, ordered_at=now - timedelta(days=30), status="done", total_minor=400_000)
        s.row("biz_orders", customer_id=cust, ordered_at=now - timedelta(days=5), status="cancelled", total_minor=7)
        case, started = uuid4(), now
        c.execute(text("""INSERT INTO cases(id, organization_id, process_key, process_version, title, status, step_key,
            step_started_at, step_due_at, department, assignee_type, assignee_id, subject_type, subject_ref)
          VALUES (:id, :org, 'repurchase', 1, 'Mời mua lại', 'open', 'contact', :at, :at, 'sales', 'agent', :agent,
            'customer', :cust)"""), {"id": case, "org": octx["a"], "at": started, "agent": octx["sales_agent"],
                                     "cust": str(cust)})
        c.execute(text("""INSERT INTO case_drafts(id, organization_id, case_id, step_key, step_started_at, agent_id,
            template_key, body)
          VALUES (:id, :org, :case, 'contact', :at, :agent, 'repurchase.contact', 'Dạ chào')"""),
                  {"id": uuid4(), "org": octx["a"], "case": case, "at": started, "agent": octx["sales_agent"]})
    [card] = cards(octx)["cards"]
    assert (card["kind"], card["hand"], card["hand_minor"]) == ("repurchase", 1, 400_000)


def test_nc_210_10_a_page_left_open_cannot_send_the_old_amount(octx):  # noqa: F811
    app = connect(octx)
    debt, _row, d = ready(octx)
    [item] = collect(octx)["items"]  # the page as the owner loaded it
    sql(octx, "UPDATE biz_receivables SET paid_minor=700000 WHERE id=:d", d=debt)
    assert many(octx, [item["id"]]).json() == {"queued": 0, "skipped": {"old_amount": 1}}
    one = sign_in(octx).post(f"/org/agent-staff/drafts/{d['id']}/zalo", json={})
    assert one.status_code == 409 and one.json()["detail"] == "old_amount"  # the "AI làm thay" page too
    assert app_get(octx, app["key"]).json()["items"] == []
    assert sign_in(octx).post(f"/org/agent-staff/drafts/{d['id']}/redraft").status_code == 200
    assert many(octx, [item["id"]]).json() == {"queued": 1, "skipped": {}}
    [sent] = app_get(octx, app["key"]).json()["items"]
    assert "800.000 đ" in sent["text"] and "1.000.000" not in sent["text"]


def test_nc_210_11_nothing_goes_on_figures_older_than_a_day(octx):  # noqa: F811
    connect(octx)
    debt, _row, d = ready(octx)
    source = "UPDATE data_sources SET last_synced_at=:t WHERE id=(SELECT source_id FROM biz_receivables WHERE id=:d)"
    for at in (datetime.now(UTC) - timedelta(hours=25), None):
        sql(octx, source, t=at, d=debt)
        assert many(octx, [d["id"]]).json() == {"queued": 0, "skipped": {"old_data": 1}}
    sql(octx, source, t=datetime.now(UTC), d=debt)
    assert many(octx, [d["id"]]).json()["queued"] == 1


def test_nc_210_12_which_texts_name_an_old_amount():
    assert not draft_facts.old_amount("còn 1.000.000 đ", 1_000_000)
    assert draft_facts.old_amount("còn 1.000.000 đ", 800_000)
    assert draft_facts.old_amount("còn 1.000.000 đ", 0) and draft_facts.old_amount("nhắc nợ", 0)
    assert not draft_facts.old_amount("Anh chị ghé thanh toán giúp em, máy số 2 đã xong", 800_000)  # no amount named


@pytest.mark.parametrize("written", ["1.000.000 đ", "1.000.000đ", "1.000.000 VNĐ", "1,000,000 vnd", "1000000 đồng", "1tr",
                                     "1 triệu", "1,0 tr", "1.000k", "1000 nghìn", "1.000.000", "1.000.000 VNĐ."])
def test_nc_210_13_the_owner_may_write_the_amount_in_other_ways(written):
    # review #438 L1: only "X đ" was recognised, so the old debt still went out as "1.000.000 VNĐ" or "1tr"
    body = f"Anh chị còn nợ {written}, nhờ thanh toán giúp em"
    assert draft_facts.amounts(body) == {1_000_000}
    assert draft_facts.old_amount(body, 800_000) and not draft_facts.old_amount(body, 1_000_000)


def test_nc_210_14_what_is_and_is_not_money():
    assert draft_facts.amounts("còn 1tr2, 1,5 triệu và 850k") == {1_200_000, 1_500_000, 850_000}
    assert draft_facts.amounts("gọi 0901.234.567 hoặc 0901234567, máy HP 1102, 3 hộp mực, ngày 24.12.2026, 5 kg, 2 trang") == set()
    assert draft_facts.amounts(unicodedata.normalize("NFD", "còn 1 triệu")) == {1_000_000}
