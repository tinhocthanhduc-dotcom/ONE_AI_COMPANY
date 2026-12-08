"""ONE-038 PR3: Finance and Auditor follow ONE's own books (fake provider, isolated PostgreSQL)."""
import json
from datetime import timedelta
from uuid import uuid4

import auditor_agent
import pytest
import test_auditor_agent as ta
import test_finance_agent as tf
from sqlalchemy import text

budget_context = tf.budget_context
context = tf.context
model_ctx = tf.model_ctx
fctx, actx = tf.fctx, ta.actx
SECRET_CUSTOMER = "Khách Bí Mật 0912345678"
TABLES = ("ledger_capital", "ledger_expenses", "ledger_payments", "ledger_invoices", "ledger_subscriptions",
          "ledger_customers", "ledger_plans")


def books(ctx, org, user, cash_negative=False):
    """An overdue issued invoice for a linked customer; an expense larger than capital when asked."""
    start = tf.TODAY - timedelta(days=6)
    with ctx["admin"].begin() as c:
        cust = uuid4()
        c.execute(text("""INSERT INTO ledger_customers(id, organization_id, name, client_org_id, created_by)
          VALUES (:id, :o, :n, :b, :u)"""), {"id": cust, "o": org, "n": SECRET_CUSTOMER, "b": ctx["b"], "u": user})
        c.execute(text("""INSERT INTO ledger_invoices(id, organization_id, number, customer_id, description, amount_minor,
            issue_date, due_date, status, issued_at, issued_by, created_by)
          VALUES (:id, :o, 'ONE-2026-0001', :c, :n, 2000000, :d, :d, 'issued', now(), :u, :u)"""),
                  {"id": uuid4(), "o": org, "c": cust, "n": SECRET_CUSTOMER, "d": start, "u": user})
        c.execute(text("""INSERT INTO ledger_capital(id, organization_id, kind, amount_minor, occurred_on, created_by)
          VALUES (:id, :o, 'contribution', 1000000, :d, :u)"""), {"id": uuid4(), "o": org, "d": start, "u": user})
        c.execute(text("""INSERT INTO ledger_expenses(id, organization_id, category, amount_minor, spent_on, description, created_by)
          VALUES (:id, :o, 'server', :amount, :d, 'VPS', :u)"""),
                  {"id": uuid4(), "o": org, "amount": 3_000_000 if cash_negative else 400_000, "d": start, "u": user})


def wipe(ctx):
    with ctx["admin"].begin() as c:
        for table in TABLES:
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), ctx)


@pytest.fixture
def lfctx(fctx, monkeypatch):
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(fctx["a"]))
    yield fctx
    wipe(fctx)


@pytest.fixture
def lactx(actx, monkeypatch):
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(actx["a"]))
    yield actx
    wipe(actx)


def test_nc_038_11_finance_cites_ledger_facts_without_names(lfctx, monkeypatch):
    ctx = lfctx
    books(ctx, ctx["a"], ctx["owner"])
    facts, _labels, _truncated = tf.expected_facts(ctx)
    assert facts["ledger.revenue_minor"] == 2_000_000 and facts["ledger.expenses.server_minor"] == 400_000
    assert facts["ledger.profit_minor"] == 1_600_000 and facts["ledger.overdue_invoices"] == 1
    assert facts["ledger.cash_minor"] == 1_000_000 - 400_000 and facts["ledger.customers"] == 1
    response = tf.VALID | {"observations": [*tf.VALID["observations"],
                                            {"metric": "ledger.profit_minor", "comment": "ONE có lãi trong kỳ."}]}
    models = tf.use_response(monkeypatch, response)
    _run, error = tf.run_worker(ctx)
    assert error is None, error
    [row] = tf.reports(ctx)
    report = row["report"]
    assert report["facts_source"] == "cost_report,ledger"
    assert report["observations"][-1] == {"metric": "ledger.profit_minor", "value": 1_600_000, "comment": "ONE có lãi trong kỳ."}
    prompt = models[0].prompts[0]
    assert '"ledger.revenue_minor": 2000000' in prompt
    assert SECRET_CUSTOMER not in prompt and "0912345678" not in prompt
    assert SECRET_CUSTOMER not in json.dumps(report, ensure_ascii=False)


def test_nc_038_12_no_ledger_facts_outside_the_one_organization(lfctx, monkeypatch):
    ctx = lfctx
    books(ctx, ctx["a"], ctx["owner"])
    monkeypatch.setenv("ONE_HOUSE_ORG_ID", str(ctx["b"]))
    facts, _labels, _truncated = tf.expected_facts(ctx)
    assert not [k for k in facts if k.startswith("ledger.")]
    monkeypatch.delenv("ONE_HOUSE_ORG_ID")
    afacts, flags, _ = ta.facts_for(ctx, ctx["a"])
    assert not [k for k in afacts if k.startswith("ledger.")] and not [f for f in flags if f.startswith("ledger_")]


def test_nc_038_13_auditor_raises_ledger_flags(lactx, monkeypatch):
    ctx = lactx
    facts, flags, _ = ta.facts_for(ctx, ctx["a"])
    # Empty books: only the missing AI cost import of last month (ONE itself) is flagged.
    assert flags.get("ledger_ai_cost_not_imported") == {"metric": "ledger.ai_cost_missing_sources", "value": 1}
    assert "ledger_invoices_overdue" not in flags and "ledger_cash_negative" not in flags
    books(ctx, ctx["a"], ctx["owner"], cash_negative=True)
    facts, flags, _ = ta.facts_for(ctx, ctx["a"])
    assert flags["ledger_invoices_overdue"] == {"metric": "ledger.overdue_invoices", "value": 1}
    assert flags["ledger_cash_negative"] == {"metric": "ledger.cash_minor", "value": 1_000_000 - 3_000_000}
    assert flags["ledger_ai_cost_not_imported"]["value"] == 2  # ONE and the linked customer
    ta.use_response(monkeypatch, auditor_agent.synthetic_report(flags))
    _run, error = ta.run_worker(ctx)
    assert error is None, error
    [row] = ta.reports(ctx)
    assert {"ledger_invoices_overdue", "ledger_cash_negative", "ledger_ai_cost_not_imported"} <= set(row["report"]["flags"])
    assert row["report"]["overall"] != "ok" and row["report"]["facts_source"].endswith(",ledger")
    assert SECRET_CUSTOMER not in json.dumps(row["report"], ensure_ascii=False)
    # A report that ignores a ledger flag is refused.
    clean = auditor_agent.synthetic_report({k: v for k, v in flags.items() if k != "ledger_cash_negative"})
    with pytest.raises(ValueError, match="ledger_cash_negative"):
        auditor_agent.check_report(auditor_agent.AuditReport.model_validate_json(clean), facts, flags)
