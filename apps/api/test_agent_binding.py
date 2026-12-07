"""Agent task binding and immutable run snapshot against PostgreSQL."""
from uuid import uuid4

import pytest
import test_tasks
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import sign_in
from worker import claim

context = test_tasks.context
task_context = test_tasks.task_context


@pytest.fixture
def agents(task_context):
    ctx = task_context
    ctx['agent'], ctx['foreign'], ctx['disabled'] = uuid4(), uuid4(), uuid4()
    with ctx['admin'].begin() as c:
        c.execute(text("""INSERT INTO agents(id,organization_id,role_key,status) VALUES
          (:agent,:a,'fake','active'),(:foreign,:b,'fake','active'),(:disabled,:a,'fake','suspended')"""), ctx)
    return ctx


def payload(agent=None):
    return {'title': 'fake', 'input': {}, 'assignee_type': 'agent', 'agent_id': str(agent) if agent else None}


def test_create_agent_task_rejects_missing_foreign_and_suspended(agents):
    client = sign_in(agents)
    for agent in (None, agents['foreign'], agents['disabled']):
        assert test_tasks.create(client, payload=payload(agent)).status_code == 422
    assert test_tasks.create(client, payload={'title': 'fake', 'input': {}, 'agent_id': str(agents['agent'])}).status_code == 422


def test_agent_snapshot_and_db_guards(agents):
    ctx = agents
    client = sign_in(ctx)
    task = test_tasks.create(client, payload=payload(ctx['agent'])).json()
    assert client.post(f"/org/tasks/{task['id']}/transition", json={'to': 'ready', 'expected_version': 1}).status_code == 200
    with tenant_transaction(engine(), TenantContext(ctx['a'])) as c:
        run = claim(c, uuid4())
    assert run['agent_id'] == ctx['agent']
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(ctx['a'])) as c:
        c.execute(text('UPDATE task_runs SET agent_id=NULL WHERE id=:id'), {'id': run['id']})
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(ctx['a'])) as c:
        # ONE-023: status may change (admin API); role_key and tenant may not.
        c.execute(text('UPDATE agents SET role_key=\'finance\' WHERE id=:id'), {'id': ctx['agent']})


def test_suspended_agent_cannot_be_claimed(agents):
    ctx = agents
    client = sign_in(ctx)
    task = test_tasks.create(client, payload=payload(ctx['agent'])).json()
    assert client.post(f"/org/tasks/{task['id']}/transition", json={'to': 'ready', 'expected_version': 1}).status_code == 200
    with ctx['admin'].begin() as c:
        c.execute(text("UPDATE agents SET status='suspended' WHERE id=:id"), {'id': ctx['agent']})
    assert client.post(f"/org/tasks/{task['id']}/claim").status_code == 409
    with tenant_transaction(engine(), TenantContext(ctx['a'])) as c:
        assert claim(c, uuid4()) is None


def test_run_cannot_use_another_agent(agents):
    ctx = agents
    client = sign_in(ctx)
    task = test_tasks.create(client, payload=payload(ctx['agent'])).json()
    assert client.post(f"/org/tasks/{task['id']}/transition", json={'to': 'ready', 'expected_version': 1}).status_code == 200
    with tenant_transaction(engine(), TenantContext(ctx['a'])) as c:
        c.execute(text("UPDATE tasks SET state='running' WHERE id=:id"), {'id': task['id']})
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(ctx['a'])) as c:
        c.execute(text("INSERT INTO task_runs(id,organization_id,task_id,attempt,worker_id,status,agent_id) VALUES (:id,:org,:task,1,:worker,'running',:agent)"),
                  {'id': uuid4(), 'org': ctx['a'], 'task': task['id'], 'worker': ctx['owner'], 'agent': ctx['foreign']})


def test_user_claim_copies_agent_snapshot(agents):
    ctx = agents
    client = sign_in(ctx)
    task = test_tasks.create(client, payload=payload(ctx['agent'])).json()
    assert client.post(f"/org/tasks/{task['id']}/transition", json={'to': 'ready', 'expected_version': 1}).status_code == 200
    assert client.post(f"/org/tasks/{task['id']}/claim").status_code == 200
    with ctx['admin'].connect() as c:
        assert c.scalar(text('SELECT agent_id FROM task_runs WHERE task_id=:id'), {'id': task['id']}) == ctx['agent']


def test_legacy_agent_without_binding_is_not_claimed(agents):
    ctx = agents
    task_id = uuid4()
    with ctx['admin'].begin() as c:
        c.execute(text('ALTER TABLE tasks DROP CONSTRAINT tasks_agent_assignment'))
        c.execute(text("""INSERT INTO tasks(id,organization_id,title,input,state,assignee_type,created_by,idempotency_key,request_hash)
          VALUES (:id,:org,'legacy','{}','ready','agent',:user,:key,:hash)"""),
          {'id': task_id, 'org': ctx['a'], 'user': ctx['owner'], 'key': str(task_id), 'hash': '0' * 64})
        c.execute(text("ALTER TABLE tasks ADD CONSTRAINT tasks_agent_assignment CHECK ((assignee_type='agent') = (agent_id IS NOT NULL)) NOT VALID"))
    with tenant_transaction(engine(), TenantContext(ctx['a'])) as c:
        assert claim(c, uuid4()) is None
    client = sign_in(ctx)
    assert client.post(f'/org/tasks/{task_id}/claim').status_code == 409


def test_task_create_rejects_client_organization_id(agents):
    client = sign_in(agents)
    data = payload(agents['agent'])
    data['organization_id'] = str(agents['b'])
    assert test_tasks.create(client, payload=data).status_code == 422


def test_preexisting_user_task_idempotency_hash_is_preserved(agents):
    import hashlib
    import json

    ctx = agents
    key = str(uuid4())
    old_payload = {'title': 'fake', 'input': {}, 'business_unit_id': None, 'assignee_type': 'user',
                   'assignee_id': None, 'priority': 0, 'due_at': None}
    canonical = json.dumps(old_payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    task_id = uuid4()
    with ctx['admin'].begin() as c:
        c.execute(text("""INSERT INTO tasks(id,organization_id,title,input,assignee_type,created_by,idempotency_key,request_hash)
          VALUES (:id,:org,'fake','{}','user',:user,:key,:hash)"""),
          {'id': task_id, 'org': ctx['a'], 'user': ctx['owner'], 'key': key,
           'hash': hashlib.sha256(canonical.encode()).hexdigest()})
    response = test_tasks.create(sign_in(ctx), key=key, payload={'title': 'fake', 'input': {}})
    assert response.status_code == 200 and response.json()['id'] == str(task_id)


def test_one_app_cannot_create_task_for_inactive_agent(agents):
    ctx = agents
    for agent in (ctx['disabled'], ctx['foreign']):
        with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(ctx['a'])) as c:
            c.execute(text("""INSERT INTO tasks(id,organization_id,title,input,assignee_type,agent_id,created_by,idempotency_key,request_hash)
              VALUES (:id,:org,'fake','{}','agent',:agent,:creator,:key,:hash)"""),
              {'id': uuid4(), 'org': ctx['a'], 'agent': agent, 'creator': ctx['owner'], 'key': str(uuid4()), 'hash': '0' * 64})
