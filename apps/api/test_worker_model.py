"""End-to-end fake model worker using isolated PostgreSQL and a forked handler."""
import asyncio
import multiprocessing
from functools import partial
from uuid import uuid4

import pytest
import test_budget
import worker
from main import engine
from model_gateway import ClaimedRun, FakeProviderModel, ModelGateway, RunUnavailable
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

budget_context = test_budget.budget_context
context = test_budget.context


@pytest.fixture
def model_ctx(budget_context):
    ctx = budget_context
    ctx['worker_task'] = uuid4()
    with ctx['admin'].begin() as c:
        c.execute(text("INSERT INTO policy_versions(id,organization_id,version,document,created_by) VALUES (:id,:org,1,'{}',:user)"),
                  {'id': uuid4(), 'org': ctx['a'], 'user': ctx['owner']})
        c.execute(text("""INSERT INTO tasks(id,organization_id,title,input,state,assignee_type,agent_id,created_by,idempotency_key,request_hash)
          VALUES (:id,:org,'fake','{}','ready','agent',:agent,:user,:key,:hash)"""),
          {'id': ctx['worker_task'], 'org': ctx['a'], 'agent': ctx['agent'], 'user': ctx['owner'],
           'key': str(uuid4()), 'hash': '0' * 64})
    yield ctx
    with ctx['admin'].begin() as c:
        c.execute(text('DELETE FROM approvals WHERE organization_id=:org'), {'org': ctx['a']})
        c.execute(text('DELETE FROM policy_versions WHERE organization_id=:org'), {'org': ctx['a']})


def run_worker(ctx, worker_id):
    return worker.process_once(engine(), ctx['a'], worker_id, partial(worker.model_fake_handler, engine()),
                               lease_seconds=3, run_timeout=5, agent_only=True)


def test_fake_worker_claims_snapshots_and_creates_pending_approval(model_ctx):
    ctx = model_ctx
    assert run_worker(ctx, uuid4())
    with ctx['admin'].connect() as c:
        run = c.execute(text('SELECT id,status,agent_id FROM task_runs WHERE task_id=:task'), {'task': ctx['worker_task']}).one()
        assert (run.status, run.agent_id) == ('done', ctx['agent'])
        assert c.scalar(text('SELECT state FROM tasks WHERE id=:task'), {'task': ctx['worker_task']}) == 'done'
        assert c.scalar(text('SELECT count(*) FROM approvals WHERE task_id=:task AND status=\'pending\''), {'task': ctx['worker_task']}) == 1
        assert c.scalar(text('SELECT count(*) FROM outbound_actions WHERE organization_id=:org'), {'org': ctx['a']}) == 0
        spent = dict(c.execute(text('SELECT scope_id,spent_minor FROM budget_accounts WHERE id IN (:a,:b,:c,:d)'),
                               {k: ctx['accounts'][v] for k, v in zip(('a','b','c','d'), ('org','unit','agent','agent2'), strict=True)}).all())
    assert spent[ctx['a']] == spent[ctx['unit']] == spent[ctx['agent']] == 40
    assert spent[ctx['agent2']] == 0


def test_unknown_usage_is_not_overwritten_by_worker(model_ctx, monkeypatch):
    ctx = model_ctx
    monkeypatch.setattr(worker, 'FakeProviderModel', lambda **kwargs: FakeProviderModel(tokens_in=0, **kwargs))
    worker_id = uuid4()
    assert run_worker(ctx, worker_id)
    with ctx['admin'].connect() as c:
        run = c.execute(text('SELECT id,status,error_code FROM task_runs WHERE task_id=:task'), {'task': ctx['worker_task']}).one()
        assert (run.status, run.error_code) == ('failed', 'usage_unknown')
        assert c.scalar(text('SELECT state FROM tasks WHERE id=:task'), {'task': ctx['worker_task']}) == 'blocked'
        assert c.scalar(text('SELECT reserved_minor FROM budget_accounts WHERE id=:id'), {'id': ctx['accounts']['agent']}) == 2000
    with tenant_transaction(engine(), TenantContext(ctx['a'])) as c:
        assert not worker.complete(c, run.id, worker_id)
        assert not worker.fail(c, run.id, worker_id)


def test_gateway_rejects_agent_different_from_run_snapshot(budget_context):
    ctx = budget_context
    fake = FakeProviderModel()
    forged = ClaimedRun(TenantContext(ctx['a']), ctx['run'], ctx['owner'], ctx['agent2'])
    with pytest.raises(RunUnavailable):
        asyncio.run(ModelGateway(engine(), forged).model('forged', fake).request([], None, None))
    assert fake.calls == 0
    with ctx['admin'].connect() as c:
        assert c.scalar(text('SELECT count(*) FROM usage_ledger WHERE task_run_id=:id'), {'id': ctx['run']}) == 0


def test_agent_worker_timeout_recovers(model_ctx):
    ctx = model_ctx
    event = multiprocessing.get_context('fork').Event()
    assert worker.process_once(engine(), ctx['a'], uuid4(), lambda _run: event.wait(),
                               lease_seconds=1, run_timeout=1, agent_only=True)
    with ctx['admin'].connect() as c:
        assert c.scalar(text('SELECT status FROM task_runs WHERE task_id=:task'), {'task': ctx['worker_task']}) == 'timed_out'
        assert c.scalar(text('SELECT state FROM tasks WHERE id=:task'), {'task': ctx['worker_task']}) == 'ready'


def test_downgrade_refuses_to_discard_agent_snapshots(budget_context):
    import os
    import subprocess

    ctx = budget_context
    result = subprocess.run(['alembic', 'downgrade', '007_outbound'], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and 'agent bindings would be lost' in result.stderr
    with ctx['admin'].connect() as c:
        assert c.scalar(text('SELECT version_num FROM alembic_version')) == '026_strategy_product_engineering'
        assert c.scalar(text('SELECT agent_id FROM task_runs WHERE id=:id'), {'id': ctx['run']}) == ctx['agent']


def test_heartbeat_and_gateway_do_not_deadlock(model_ctx):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    ctx = model_ctx
    worker_id = uuid4()
    with tenant_transaction(engine(), TenantContext(ctx['a'])) as c:
        run = worker.claim(c, worker_id, lease_seconds=5, run_timeout=10, agent_only=True)
    claim = ClaimedRun(TenantContext(ctx['a']), run['id'], worker_id, run['agent_id'])
    barrier = Barrier(2)

    def call_model():
        barrier.wait(timeout=3)
        return asyncio.run(ModelGateway(engine(), claim).model('parallel', FakeProviderModel()).request([], None, None))

    def beat():
        barrier.wait(timeout=3)
        with tenant_transaction(engine(), TenantContext(ctx['a'])) as c:
            return worker.heartbeat(c, run['id'], worker_id, lease_seconds=5)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(call_model)
        second = pool.submit(beat)
        assert first.result(timeout=5) is not None
        assert second.result(timeout=5)
