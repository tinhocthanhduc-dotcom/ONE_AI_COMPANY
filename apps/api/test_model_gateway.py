"""Fake-only gateway against a synthetic PostgreSQL database."""
import asyncio
import inspect
from uuid import uuid4

import pytest
import test_budget
from main import engine
from model_gateway import (
    BudgetDenied,
    ClaimedRun,
    FakeProviderModel,
    ModelGateway,
    RunUnavailable,
    UsageUnknown,
)
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.models.wrapper import WrapperModel
from sqlalchemy import text
from tenant import TenantContext

budget_context = test_budget.budget_context
context = test_budget.context


def model(ctx, fake=None, **kwargs):
    claim = ClaimedRun(TenantContext(ctx['a']), ctx['run'], ctx['owner'], ctx['agent'])
    return ModelGateway(engine(), claim).model('research', fake or FakeProviderModel(), **kwargs)


def request(m):
    return asyncio.run(m.request([], None, None))


def entries(ctx):
    with ctx['admin'].connect() as c:
        return c.execute(text("SELECT call_id,kind,amount_minor,tokens_in,tokens_out FROM usage_ledger WHERE task_run_id=:run ORDER BY created_at,kind"), {'run': ctx['run']}).all()


def test_reserve_then_reconcile(budget_context):
    ctx = budget_context
    m = model(ctx)
    request(m)
    rows = entries(ctx)
    assert {r.kind for r in rows} == {'reserve', 'actual', 'release'}
    assert len({r.call_id for r in rows}) == 1
    assert next(r.amount_minor for r in rows if r.kind == 'actual') == 40


def test_framework_retry_reserves_each_request(budget_context):
    class Output(BaseModel):
        result: int
    fake = FakeProviderModel(response=['{"result":"bad"}', '{"result":3}'])
    result = Agent(output_type=Output, retries=1).run_sync('synthetic', model=model(budget_context, fake))
    assert result.output.result == 3 and fake.calls == 2
    assert len({r.call_id for r in entries(budget_context) if r.kind == 'reserve'}) == 2


@pytest.mark.parametrize('tokens_in,tokens_out', [(None, None), (None, 1), (1, None), (0, 1)])
def test_missing_usage_blocks_run_and_keeps_hold(budget_context, tokens_in, tokens_out):
    ctx = budget_context
    with pytest.raises(UsageUnknown):
        request(model(ctx, FakeProviderModel(tokens_in=tokens_in, tokens_out=tokens_out)))
    assert [r.kind for r in entries(ctx)] == ['reserve']
    with ctx['admin'].connect() as c:
        assert c.execute(text('SELECT state FROM tasks WHERE id=:id'), {'id': ctx['task']}).scalar_one() == 'blocked'
        assert c.execute(text('SELECT reserved_minor FROM budget_accounts WHERE id=:id'), {'id': ctx['accounts']['org']}).scalar_one() == 2000


def test_timeout_blocks_run_and_keeps_hold(budget_context):
    fake = FakeProviderModel(delay=1)
    with pytest.raises(TimeoutError):
        request(model(budget_context, fake, timeout=.01))
    assert fake.calls == 1 and [r.kind for r in entries(budget_context)] == ['reserve']


@pytest.mark.parametrize('missing', [False, True])
def test_budget_denial_precedes_provider(budget_context, missing):
    ctx = budget_context
    with ctx['admin'].begin() as c:
        if missing:
            c.execute(text('DELETE FROM budget_accounts WHERE id=:id'), {'id': ctx['accounts']['agent']})
        else:
            c.execute(text('UPDATE budget_accounts SET limit_minor=1 WHERE id=:id'), {'id': ctx['accounts']['agent']})
    fake = FakeProviderModel()
    with pytest.raises(BudgetDenied):
        request(model(ctx, fake))
    assert fake.calls == 0 and not entries(ctx)


def test_tenant_and_worker_mismatch_fail_before_call(budget_context):
    ctx = budget_context
    for tenant, worker in [(ctx['b'], ctx['owner']), (ctx['a'], uuid4())]:
        fake = FakeProviderModel()
        claim = ClaimedRun(TenantContext(tenant), ctx['run'], worker, ctx['agent'])
        with pytest.raises(RunUnavailable):
            request(ModelGateway(engine(), claim).model('x', fake))
        assert fake.calls == 0
    assert not entries(ctx)


def test_estimating_adapters_and_replacement_refused(budget_context):
    ctx = budget_context
    for adapter in (FunctionModel(lambda m, i: None), TestModel()):
        with pytest.raises(TypeError):
            model(ctx, adapter)
    m = model(ctx)
    m.wrapped = TestModel()
    with pytest.raises(TypeError):
        request(m)
    assert not entries(ctx)


def test_streaming_and_all_wrapper_provider_paths_are_guarded(budget_context):
    m = model(budget_context)
    async def stream():
        async with m.request_stream([], None, None):
            pass
    with pytest.raises(NotImplementedError):
        asyncio.run(stream())
    for name, fn in vars(WrapperModel).items():
        if name in {'__aenter__', '__aexit__'}:
            continue
        if inspect.iscoroutinefunction(fn) or inspect.isasyncgenfunction(fn) or name == 'request_stream':
            assert name in vars(type(m)), name
    assert not entries(budget_context)


def test_reused_call_id_fails_before_second_provider_call(budget_context):
    ctx = budget_context
    first = FakeProviderModel()
    second = FakeProviderModel()
    request(model(ctx, first))
    with pytest.raises(ValueError, match='already reserved'):
        request(model(ctx, second))
    assert first.calls == 1 and second.calls == 0


def test_expired_lease_is_refused_before_provider_call(budget_context):
    ctx = budget_context
    with ctx['admin'].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE task_runs SET lease_expires_at=now()-interval '1 second' WHERE id=:id"), {'id': ctx['run']})
    fake = FakeProviderModel()
    with pytest.raises(RunUnavailable):
        request(model(ctx, fake))
    assert fake.calls == 0 and not entries(ctx)


def test_lease_lost_after_response_is_charged_but_result_refused(budget_context):
    ctx = budget_context
    fake = FakeProviderModel(delay=.1)
    async def run():
        async def expire():
            while not fake.calls:
                await asyncio.sleep(.001)
            with ctx['admin'].begin() as c:
                c.execute(text('SET LOCAL session_replication_role = replica'))
                c.execute(text("UPDATE task_runs SET lease_expires_at=now()-interval '1 second' WHERE id=:id"), {'id': ctx['run']})
        job = asyncio.create_task(expire())
        try:
            with pytest.raises(RunUnavailable):
                await model(ctx, fake).request([], None, None)
        finally:
            await job
    asyncio.run(run())
    assert {r.kind for r in entries(ctx)} == {'reserve', 'actual', 'release'}
