"""ONE-007 outbound safety tests using fake channels and isolated PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from channels import FakeIdempotent, FakeLookupOnly, FakeNoLookup
from main import engine
from outbound import _finish, claim, deliver, recover_expired
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_approvals import actx as approval_context
from test_approvals import context as auth_context
from test_approvals import make_second_admin, user_outbound

context = auth_context
actx = approval_context


@pytest.fixture
def octx(actx):
    ctx = actx
    admin = make_second_admin(ctx)
    approval = user_outbound(ctx, ctx["viewer"])
    assert ctx["owner_client"].post(f"/org/approvals/{approval['id']}/decide", json={"decision": "approved"}).status_code == 200
    with ctx["admin"].connect() as c:
        action = c.execute(text("SELECT * FROM outbound_actions WHERE approval_id=:id"), {"id": approval["id"]}).mappings().one()
    ctx["approval"] = approval
    ctx["outbound"] = dict(action)
    yield ctx
    admin.close()


def action(ctx):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT * FROM outbound_actions WHERE id=:id"), {"id": ctx["outbound"]["id"]}).mappings().one()


def send(ctx, channel, *, retry=False):
    return deliver(engine(), ctx["a"], ctx["outbound"]["id"], uuid4(), channel, retry=retry)


def test_nc_007_05_idempotency_key_reused_after_lost_response(octx):
    ctx = octx
    channel = FakeIdempotent(lose_first_response=True)
    assert send(ctx, channel) == "failed"
    key = ctx["outbound"]["execution_key"]
    assert len(channel.received) == 1 and key in channel.received
    assert send(ctx, channel, retry=True) == "sent"
    assert len(channel.received) == 1 and channel.attempts == 2
    assert action(ctx)["execution_key"] == key and action(ctx)["attempts"] == 2
    assert send(ctx, channel, retry=True) == "not_claimed"


def test_nc_007_06_unknown_without_lookup_does_not_retry(octx):
    ctx = octx
    channel = FakeNoLookup(lose_response=True)
    assert send(ctx, channel) == "needs_reconciliation"
    assert send(ctx, channel) == "not_claimed"
    assert send(ctx, channel, retry=True) == "not_claimed"
    assert len(channel.received) == 1
    assert action(ctx)["status"] == "needs_reconciliation"


def test_nc_007_07_one_outbound_per_approval(octx):
    ctx = octx
    with pytest.raises(DBAPIError) as error, tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("""INSERT INTO outbound_actions(id,organization_id,approval_id,execution_key,channel)
          VALUES (:id,:org,:approval,:key,'email')"""),
          {"id": uuid4(), "org": ctx["a"], "approval": ctx["outbound"]["approval_id"], "key": uuid4()})
    assert error.value.orig.sqlstate == "23505"


@pytest.mark.parametrize("lookup_result", ["not_found", "in_progress"])
def test_nc_007_08_lookup_ambiguous_never_resends(octx, lookup_result):
    ctx = octx
    channel = FakeLookupOnly(lose_response=True, lookup_result=lookup_result)
    assert send(ctx, channel) == "needs_reconciliation"
    assert channel.lookups == 1 and len(channel.received) == 1
    assert send(ctx, channel, retry=True) == "not_claimed"
    assert len(channel.received) == 1


def test_nc_007_09_two_workers_only_one_sends(octx):
    ctx = octx
    channel = FakeNoLookup()
    barrier = Barrier(2)
    def attempt(_):
        barrier.wait()
        return send(ctx, channel)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, range(2)))
    assert sorted(outcomes) == ["not_claimed", "sent"]
    assert len(channel.received) == 1 and action(ctx)["attempts"] == 1


def test_expired_lease_needs_reconciliation_and_fences_old_worker(octx):
    ctx = octx
    channel = FakeNoLookup()
    worker = uuid4()
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        claimed = claim(c, ctx["outbound"]["id"], worker, channel)
    assert claimed is not None
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE outbound_actions SET lease_expires_at=now()-interval '1 second' WHERE id=:id"), {"id": claimed["id"]})
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        assert recover_expired(c) == 1
        assert not _finish(c, claimed, "sent", message_id="late")
    assert action(ctx)["status"] == "needs_reconciliation"
    assert send(ctx, channel) == "not_claimed" and channel.received == []


def test_stale_policy_blocks_delivery(octx):
    ctx = octx
    assert ctx["owner_client"].post("/org/policy-versions", json={"document": {"outbound": "new"}}).status_code == 201
    channel = FakeNoLookup()
    assert send(ctx, channel) == "not_claimed"
    assert channel.received == [] and action(ctx)["status"] == "pending"


def test_idempotent_retry_after_crash_reuses_key_and_fences_attempt(octx):
    ctx = octx
    channel = FakeIdempotent()
    worker = uuid4()
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        first = claim(c, ctx["outbound"]["id"], worker, channel)
    assert first is not None
    channel.send(first["execution_key"], {"synthetic": True})  # accepted, response lost in crash
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE outbound_actions SET lease_expires_at=now()-interval '1 second' WHERE id=:id"), {"id": first["id"]})
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        assert recover_expired(c) == 1
        assert action(ctx)["status"] == "sending"  # uncommitted recovery is not visible outside
    assert action(ctx)["status"] == "needs_reconciliation"
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        second = claim(c, first["id"], worker, channel, retry=True)
        assert second["attempts"] == first["attempts"] + 1
        assert second["execution_key"] == first["execution_key"]
        assert not _finish(c, first, "sent", message_id="stale")
    channel.send(second["execution_key"], {"synthetic": True})
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        assert _finish(c, second, "sent", message_id="fake")
    assert len(channel.received) == 1 and channel.attempts == 2


def test_non_idempotent_mode_cannot_be_switched_after_expiry(octx):
    ctx = octx
    channel = FakeNoLookup()
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        first = claim(c, ctx["outbound"]["id"], uuid4(), channel)
    with pytest.raises(DBAPIError) as error, tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("UPDATE outbound_actions SET delivery_mode='idempotent' WHERE id=:id"), {"id": first["id"]})
    assert error.value.orig.sqlstate == "23514"
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE outbound_actions SET lease_expires_at=now()-interval '1 second' WHERE id=:id"), {"id": first["id"]})
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        assert recover_expired(c) == 1
    assert send(ctx, FakeIdempotent(), retry=True) == "not_claimed"
    assert action(ctx)["status"] == "needs_reconciliation"


def test_recovery_fences_inflight_sender_without_resending(octx):
    from threading import Event

    ctx = octx
    accepted, release = Event(), Event()
    class BlockingChannel(FakeNoLookup):
        def send(self, execution_key, payload):
            result = super().send(execution_key, payload)
            accepted.set()
            if not release.wait(timeout=10):
                raise RuntimeError("test channel was not released")
            return result
    channel = BlockingChannel()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(send, ctx, channel)
        try:
            assert accepted.wait(timeout=5)
            with ctx["admin"].begin() as c:
                c.execute(text("UPDATE outbound_actions SET lease_expires_at=now()-interval '1 second' WHERE id=:id"), {"id": ctx["outbound"]["id"]})
            with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
                assert recover_expired(c) == 1
        finally:
            release.set()
        assert future.result(timeout=5) == "lease_lost"
    assert action(ctx)["status"] == "needs_reconciliation"
    assert send(ctx, channel, retry=True) == "not_claimed"
    assert len(channel.received) == 1


def test_outbound_discovery_and_opt_in_poll(octx):
    from outbound import process_next

    ctx = octx
    channel = FakeIdempotent(lose_first_response=True)
    with engine().connect() as c:
        due = c.execute(text("SELECT * FROM outbound_due_organizations()"))
        assert list(due.keys()) == ["organization_id"]
        assert ctx["a"] in due.scalars().all()
    registry = {"email": channel}
    assert process_next(engine(), ctx["a"], uuid4(), registry) == "failed"
    assert process_next(engine(), ctx["a"], uuid4(), registry) == "sent"
    assert process_next(engine(), ctx["a"], uuid4(), registry) == "idle"
    assert channel.attempts == 2 and len(channel.received) == 1


def test_claim_is_tenant_scoped_and_suspension_denies_send(octx):
    ctx = octx
    channel = FakeNoLookup()
    with tenant_transaction(engine(), TenantContext(ctx["b"])) as c:
        assert claim(c, ctx["outbound"]["id"], uuid4(), channel) is None
        assert recover_expired(c) == 0
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE organizations SET status='suspended' WHERE id=:id"), {"id": ctx["a"]})
    assert send(ctx, channel) == "not_claimed"
    assert channel.received == [] and action(ctx)["status"] == "pending"


def test_claim_audit_failure_rolls_back(octx, monkeypatch):
    import outbound

    ctx = octx
    def fail(*args, **kwargs):
        raise RuntimeError("synthetic audit failure")
    monkeypatch.setattr(outbound.audit, "record", fail)
    channel = FakeNoLookup()
    with pytest.raises(RuntimeError, match="synthetic audit failure"):
        send(ctx, channel)
    assert channel.received == [] and action(ctx)["status"] == "pending"


def test_policy_write_cannot_race_approval_bound_send(octx):
    from threading import Event

    ctx = octx
    accepted, release = Event(), Event()
    class BlockingChannel(FakeNoLookup):
        def send(self, execution_key, payload):
            accepted.set()
            if not release.wait(timeout=10):
                raise RuntimeError("test channel was not released")
            return super().send(execution_key, payload)
    channel = BlockingChannel()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(send, ctx, channel)
        try:
            assert accepted.wait(timeout=5)
            with pytest.raises(DBAPIError) as error, tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
                c.execute(text("SET LOCAL lock_timeout = '100ms'"))
                c.execute(text("""INSERT INTO policy_versions(id,organization_id,version,document,created_by)
                  VALUES (:id,:org,2,'{}',:user)"""), {"id": uuid4(), "org": ctx["a"], "user": ctx["owner"]})
            assert error.value.orig.sqlstate == "55P03"
        finally:
            release.set()
        assert future.result(timeout=5) == "sent"
    assert len(channel.received) == 1


def test_sending_without_lease_is_reconciled_and_never_retried(octx):
    ctx = octx
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE outbound_actions SET status='sending',lease_expires_at=NULL WHERE id=:id"), {"id": ctx["outbound"]["id"]})
    with engine().connect() as c:
        assert ctx["a"] in c.execute(text("SELECT organization_id FROM outbound_due_organizations()")).scalars().all()
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        assert recover_expired(c) == 1
    assert action(ctx)["status"] == "needs_reconciliation"
    assert send(ctx, FakeIdempotent(), retry=True) == "not_claimed"


def test_suspension_during_send_does_not_write_or_resend(octx):
    from threading import Event

    ctx = octx
    accepted, release = Event(), Event()
    class BlockingChannel(FakeNoLookup):
        def send(self, execution_key, payload):
            result = super().send(execution_key, payload)
            accepted.set()
            if not release.wait(timeout=10):
                raise RuntimeError("test channel was not released")
            return result
    channel = BlockingChannel()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(send, ctx, channel)
        try:
            assert accepted.wait(timeout=5)
            with ctx["admin"].begin() as c:
                c.execute(text("UPDATE organizations SET status='suspended' WHERE id=:id"), {"id": ctx["a"]})
        finally:
            release.set()
        assert future.result(timeout=5) == "lease_lost"
    assert action(ctx)["status"] == "sending" and len(channel.received) == 1
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE organizations SET status='active' WHERE id=:id"), {"id": ctx["a"]})
        c.execute(text("UPDATE outbound_actions SET lease_expires_at=now()-interval '1 second' WHERE id=:id"), {"id": ctx["outbound"]["id"]})
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        assert recover_expired(c) == 1
    assert action(ctx)["status"] == "needs_reconciliation"
    assert send(ctx, channel, retry=True) == "not_claimed" and len(channel.received) == 1


def test_migration_refuses_to_discard_unfinished_delivery_mode(octx):
    import os
    import subprocess

    ctx = octx
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        assert claim(c, ctx["outbound"]["id"], uuid4(), FakeNoLookup()) is not None
    result = subprocess.run(["alembic", "downgrade", "006_worker"], cwd=os.path.dirname(__file__), check=False, capture_output=True, text=True)
    assert result.returncode != 0 and "reconcile unfinished outbound actions" in result.stderr
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "026_strategy_product_engineering"


def test_audit_failure_after_send_preserves_unknown_for_reconciliation(octx, monkeypatch):
    import outbound

    ctx = octx
    original = outbound.audit.record
    def fail_result(*args, **kwargs):
        if args[2] == "outbound.result":
            raise RuntimeError("synthetic audit failure")
        return original(*args, **kwargs)
    monkeypatch.setattr(outbound.audit, "record", fail_result)
    channel = FakeNoLookup()
    with pytest.raises(RuntimeError, match="synthetic audit failure"):
        send(ctx, channel)
    assert len(channel.received) == 1 and action(ctx)["status"] == "sending"
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE outbound_actions SET lease_expires_at=now()-interval '1 second' WHERE id=:id"), {"id": ctx["outbound"]["id"]})
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        assert recover_expired(c) == 1
    assert action(ctx)["status"] == "needs_reconciliation"
    assert send(ctx, channel) == "not_claimed" and len(channel.received) == 1


def test_migration_round_trip_preserves_sent_action(octx):
    import os
    import subprocess

    ctx = octx
    assert send(ctx, FakeNoLookup()) == "sent"
    subprocess.run(["alembic", "downgrade", "006_worker"], check=True, cwd=os.path.dirname(__file__))
    subprocess.run(["alembic", "upgrade", "head"], check=True, cwd=os.path.dirname(__file__))
    assert action(ctx)["status"] == "sent" and action(ctx)["delivery_mode"] is None
