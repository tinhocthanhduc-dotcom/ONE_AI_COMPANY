"""Model-call audit and approval proposal integration with synthetic data."""
import asyncio
from uuid import uuid4

import pytest
import test_budget
from model_gateway import FakeProviderModel, run_with_approval
from sqlalchemy import text
from test_model_gateway import model

budget_context = test_budget.budget_context
context = test_budget.context


@pytest.fixture
def ready(budget_context):
    ctx = budget_context
    with ctx['admin'].begin() as c:
        c.execute(text("INSERT INTO policy_versions(id,organization_id,version,document,created_by) VALUES (:id,:org,1,'{}',:user)"),
                  {'id': uuid4(), 'org': ctx['a'], 'user': ctx['owner']})
    yield ctx
    with ctx['admin'].begin() as c:
        c.execute(text('DELETE FROM approvals WHERE organization_id=:org'), {'org': ctx['a']})
        c.execute(text('DELETE FROM policy_versions WHERE organization_id=:org'), {'org': ctx['a']})


def test_untrusted_tool_call_only_creates_pending_approval(ready):
    ctx = ready
    m = model(ctx, FakeProviderModel(response={'to': 'synthetic@example.invalid', 'body': 'synthetic-body'}))
    from model_gateway import ModelGateway
    result = asyncio.run(run_with_approval(ModelGateway(m.engine, m.context), 'approval', m.wrapped, 'synthetic-prompt'))
    assert len(result) == 1
    with ctx['admin'].connect() as c:
        approval = c.execute(text('SELECT status,action_type,requested_by FROM approvals WHERE id=:id'), {'id': result[0]}).one()
        assert approval == ('pending', 'outbound.email', ctx['agent'])
        assert c.scalar(text('SELECT count(*) FROM outbound_actions WHERE organization_id=:org'), {'org': ctx['a']}) == 0
        events = c.execute(text("SELECT action,metadata::text FROM audit_events WHERE organization_id=:org AND action IN ('model.call_started','model.call_completed','approval.requested')"), {'org': ctx['a']}).all()
    assert {row.action for row in events} == {'model.call_started', 'model.call_completed', 'approval.requested'}
    assert all('synthetic-prompt' not in row[1] and 'synthetic-body' not in row[1] and 'example.invalid' not in row[1] for row in events)


def test_no_policy_fails_closed_without_creating_approval(budget_context):
    from model_gateway import ModelGateway, RunUnavailable
    ctx = budget_context
    m = model(ctx, FakeProviderModel(response={'to': 'synthetic@example.invalid', 'body': 'synthetic'}))
    with pytest.raises(RunUnavailable, match='no policy'):
        asyncio.run(run_with_approval(ModelGateway(m.engine, m.context), 'no-policy', m.wrapped, 'synthetic'))
    with ctx['admin'].connect() as c:
        assert c.scalar(text('SELECT count(*) FROM approvals WHERE organization_id=:org'), {'org': ctx['a']}) == 0


@pytest.mark.parametrize('event,expected_calls,expected_kinds', [
    ('model.call_started', 0, set()),
    ('model.call_completed', 1, {'reserve'}),
])
def test_audit_failure_rolls_back_corresponding_budget_transaction(budget_context, monkeypatch, event, expected_calls, expected_kinds):
    import model_gateway
    ctx = budget_context
    fake = FakeProviderModel()
    original = model_gateway.audit.record

    def record(conn, organization_id, action, **kwargs):
        if action == event:
            raise RuntimeError('synthetic audit failure')
        return original(conn, organization_id, action, **kwargs)

    monkeypatch.setattr(model_gateway.audit, 'record', record)
    with pytest.raises(RuntimeError, match='synthetic audit failure'):
        asyncio.run(model(ctx, fake).request([], None, None))
    with ctx['admin'].connect() as c:
        kinds = set(c.execute(text('SELECT kind FROM usage_ledger WHERE task_run_id=:id'), {'id': ctx['run']}).scalars())
    assert fake.calls == expected_calls and kinds == expected_kinds


def test_unknown_usage_is_audited_without_prompt(budget_context):
    from model_gateway import UsageUnknown
    ctx = budget_context
    with pytest.raises(UsageUnknown):
        asyncio.run(model(ctx, FakeProviderModel(tokens_in=0)).request([], None, None))
    with ctx['admin'].connect() as c:
        events = c.execute(text("SELECT action,metadata::text FROM audit_events WHERE organization_id=:org AND action LIKE 'model.call_%'"), {'org': ctx['a']}).all()
    assert {e.action for e in events} == {'model.call_started', 'model.call_unknown'}
    assert all('synthetic' not in e[1] for e in events)
