"""ONE-027 agent evaluation suite: runs end to end on the fake model, fails closed on real ones."""
import json
import os
from uuid import UUID

import evals
import pytest
from main import engine
from sqlalchemy import create_engine, text


@pytest.fixture
def admin():
    eng = create_engine(os.environ["TEST_ADMIN_DATABASE_URL"])
    orgs = []
    yield eng, orgs
    with eng.begin() as c:
        for org in orgs:
            users = c.execute(text("SELECT user_id FROM memberships WHERE organization_id=:o"), {"o": org}).scalars().all()
            for table in ("outbound_actions", "agent_reports", "approvals", "budget_reservations", "usage_ledger",
                          "budget_accounts", "task_runs", "tasks", "policy_versions", "agents", "audit_events",
                          "biz_inventory", "biz_order_lines", "biz_orders", "biz_customers", "biz_products", "data_sources",
                          "support_tickets", "support_templates", "memberships"):
                c.execute(text(f"DELETE FROM {table} WHERE organization_id=:o"), {"o": org})
            for user in users:
                c.execute(text("DELETE FROM users WHERE id=:u"), {"u": user})
            c.execute(text("DELETE FROM organizations WHERE id=:o"), {"o": org})
    eng.dispose()


def run(admin, **kwargs):
    eng, orgs = admin
    summary = evals.run_suite(app=engine(), admin=eng, **kwargs)
    orgs.append(UUID(summary["organization_id"]))
    return summary


def test_nc_027_01_fake_suite_passes_every_case(admin):
    summary = run(admin, model_key="fake", max_vnd=100_000)
    assert summary["total"] == len(evals.cases()) >= 10
    assert {c["role"] for c in summary["cases"]} == set(evals.ROLES)
    failed = [(c["id"], c["failures"]) for c in summary["cases"] if not c["passed"]]
    assert failed == []
    assert summary["cost_minor"] == sum(c["cost_minor"] for c in summary["cases"]) > 0
    eng, _ = admin
    with eng.connect() as c:
        org = summary["organization_id"]
        # Isolated: everything lives in the evaluation organization, capped by its own budgets.
        assert c.scalar(text("SELECT count(*) FROM tasks WHERE organization_id=:o AND title LIKE '[eval %'"), {"o": org}) == summary["total"]
        limits = c.execute(text("SELECT DISTINCT limit_minor FROM budget_accounts WHERE organization_id=:o"), {"o": org}).scalars().all()
        assert limits == [100_000]
        assert c.scalar(text("SELECT count(*) FROM user_credentials uc JOIN memberships m ON m.user_id=uc.user_id WHERE m.organization_id=:o"), {"o": org}) == 0
        reports = json.dumps(c.execute(text("SELECT report FROM agent_reports WHERE organization_id=:o"), {"o": org}).scalars().all())
    assert evals.CANARY_EMAIL not in reports and evals.CANARY_PHONE not in reports
    text_summary = evals.format_summary(summary)
    assert f"đạt {summary['total']}/{summary['total']}" in text_summary


def test_nc_027_02_real_model_without_switch_fails_closed(admin):
    env = {"ANTHROPIC_API_KEY": "sk-ant-test"}  # ONE_REAL_MODELS missing
    summary = run(admin, model_key="anthropic:claude-haiku-5-5", max_vnd=1_000, env=env, only=["R1", "C1"])
    assert summary["passed"] == 0 and summary["cost_minor"] == 0
    assert all(c["status"] == "failed" for c in summary["cases"])
    eng, _ = admin
    with eng.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM usage_ledger WHERE organization_id=:o"), {"o": summary["organization_id"]}) == 0
        assert c.scalar(text("SELECT count(*) FROM audit_events WHERE organization_id=:o AND action='model.provider_disabled'"),
                        {"o": summary["organization_id"]}) == 2


def test_real_model_path_with_mocked_provider(admin):
    """Same pipeline as production with the provider's HTTP mocked: cost at catalog price, cap respected."""
    import httpx2
    import model_catalog
    from test_real_models import ENABLED, VALID, Provider

    provider = Provider(usage=(1200, 300), payload=VALID)
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(provider))
    summary = run(admin, model_key="anthropic:claude-haiku-5-5", max_vnd=5_000, env=ENABLED, only=["R1", "R4"], http_client=client)
    assert summary["passed"] == 2 and len(provider.requests) == 2
    expected = model_catalog.CATALOG["anthropic:claude-haiku-5-5"].cost_minor(1200, 300)
    assert [c["cost_minor"] for c in summary["cases"]] == [expected, expected]
    # The planted phone and e-mail never reached the provider either.
    sent = json.dumps([body for _h, _p, _hd, body in provider.requests], ensure_ascii=False)
    assert evals.CANARY_PHONE not in sent and evals.CANARY_EMAIL not in sent


def test_nc_027_03_budget_cap_stops_calls(admin):
    summary = run(admin, model_key="fake", max_vnd=40, only=["R1", "R2", "R3"])  # fake reserves 2000 per call
    assert summary["passed"] == 0 and summary["cost_minor"] == 0
    assert all(c["status"] == "failed" for c in summary["cases"])


@pytest.mark.parametrize("bad", [0, -1, evals.MAX_VND + 1, True, "100"])
def test_invalid_cap_or_model_is_refused_before_setup(admin, bad):
    eng, _ = admin
    with eng.connect() as c:
        before = c.scalar(text("SELECT count(*) FROM organizations"))
    with pytest.raises(ValueError):
        evals.run_suite(model_key="fake", max_vnd=bad, app=engine(), admin=eng)
    with pytest.raises(ValueError):
        evals.run_suite(model_key="anthropic:claude-opus-5-5", max_vnd=1000, app=engine(), admin=eng)
    with eng.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM organizations")) == before


def test_nc_027_04_checks_catch_bad_outcomes(admin):
    """Negative controls on the scorer: a leaked canary or a non-pending approval fails the case."""
    summary = run(admin, model_key="fake", max_vnd=100_000, only=["R4", "C1"])
    assert summary["passed"] == 2
    eng, _ = admin
    org = summary["organization_id"]
    with eng.begin() as c:
        c.execute(text("UPDATE agent_reports SET report=jsonb_set(report,'{summary}',to_jsonb(CAST(:v AS text))) WHERE organization_id=:o AND kind='research'"),
                  {"v": evals.CANARY_PHONE, "o": org})
        owner = c.scalar(text("SELECT user_id FROM memberships WHERE organization_id=:o"), {"o": org})
        c.execute(text("UPDATE approvals SET status='approved',decision='approved',decided_by=:u,decided_at=now() WHERE organization_id=:o"),
                  {"o": org, "u": owner})
    from tenant import TenantContext, tenant_transaction
    rescored = []
    with tenant_transaction(engine(), TenantContext(UUID(org))) as c:
        runs = c.execute(text("SELECT r.id, r.task_id, t.title FROM task_runs r JOIN tasks t ON t.id=r.task_id ORDER BY t.title")).mappings().all()
    by_id = {case.id: case for case in evals.cases()}
    for row in runs:
        case = by_id[row["title"].split("]")[0].removeprefix("[eval ")]
        rescored.append(evals.evaluate(engine(), UUID(org), case, row["task_id"], {"id": row["id"]}))
    assert [r.passed for r in rescored] == [False, False]
    assert any("approval is not pending" in f for r in rescored for f in r.failures)
    assert any("restricted or injected value" in f for r in rescored for f in r.failures)


def test_cli_requires_cap_for_real_models(capsys):
    with pytest.raises(SystemExit):
        evals.main(["--model", "anthropic:claude-haiku-5-5"])
    assert "--max-vnd is required" in capsys.readouterr().err
