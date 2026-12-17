"""ONE-073 (ADR-0007 C01): cases moving through processes, timeline, escalation and data checks."""
import os
import subprocess
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import cases
import processes
import pytest
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_auth import context, sign_in  # noqa: F401
from test_ledger import as_role


@pytest.fixture
def cctx(context):  # noqa: F811
    ctx = context
    yield ctx
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_outbox", "collection_subjects", "case_events", "cases"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), ctx)


def create(client, **extra):
    body = {"process": "manual", "title": "Gọi lại khách hỏi máy in", "note": "Khách để lại số 0912345678"} | extra
    return client.post("/org/cases", json=body)


def row(ctx, case_id):
    with ctx["admin"].connect() as c:
        return dict(c.execute(text("SELECT * FROM cases WHERE id=:id"), {"id": case_id}).mappings().one())


def events(ctx, case_id):
    with ctx["admin"].connect() as c:
        return [dict(r) for r in c.execute(text("SELECT * FROM case_events WHERE case_id=:id ORDER BY created_at, id"),
                                           {"id": case_id}).mappings()]


def set_due(ctx, case_id, at):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE cases SET step_due_at=:at, version=version+1 WHERE id=:id"), {"at": at, "id": case_id})


def test_nc_073_01_create_masks_note_and_shows_timeline(cctx):
    owner = sign_in(cctx)
    r = create(owner, assignee={"type": "user", "id": str(cctx["owner"])})
    assert r.status_code == 201, r.text
    assert r.json()["masked_values"] == 1
    case_id = r.json()["id"]
    stored = row(cctx, case_id)
    assert stored["step_key"] == "do" and stored["status"] == "open" and stored["department"] == "owner"
    assert stored["step_due_at"] - stored["step_started_at"] <= timedelta(hours=24, seconds=5)
    (created,) = events(cctx, case_id)
    assert created["kind"] == "created" and "0912345678" not in created["note"] and "[REDACTED]" in created["note"]
    detail = owner.get(f"/org/cases/{case_id}").json()
    assert detail["case"]["process_title"] == "Việc giao tay" and detail["case"]["step_title"] == "Người phụ trách làm"
    assert [n["key"] for n in detail["case"]["next"]] == ["check"]
    assert detail["case"]["assignee_label"] == "Owner"
    listing = owner.get("/org/cases").json()
    assert listing["counts"]["open"] == 1 and listing["cases"][0]["id"] == case_id
    assert {"key": "manual", "title": "Việc giao tay"} in listing["processes"]
    with cctx["admin"].connect() as c:
        actions = c.execute(text("SELECT action, metadata::text FROM audit_events WHERE target_id=:id"), {"id": case_id}).all()
    assert [a for a, _ in actions] == ["case.create"] and "0912345678" not in actions[0][1]


def test_nc_073_02_admin_only(cctx):
    operator = as_role(cctx, "operator")
    assert operator.get("/org/cases").status_code == 403
    assert create(operator).status_code == 403


def test_nc_073_03_tenant_isolation(cctx):
    case_id = create(sign_in(cctx)).json()["id"]
    with tenant_transaction(engine(), TenantContext(cctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM cases")) == 0
        assert c.scalar(text("SELECT count(*) FROM case_events")) == 0
        assert c.scalar(text("SELECT count(*) FROM org_member_directory() WHERE user_id = :o"), {"o": cctx["owner"]}) == 0
        with pytest.raises(DBAPIError):
            c.execute(text("""INSERT INTO case_events(id, organization_id, case_id, kind, actor_type)
              VALUES (:id, :a, :case, 'note', 'system')"""), {"id": uuid4(), "a": cctx["a"], "case": case_id})


def test_nc_073_04_only_listed_steps_and_closed_is_final(cctx):
    owner = sign_in(cctx)
    case_id = create(owner).json()["id"]
    assert owner.post(f"/org/cases/{case_id}/advance", json={"to_step": "done"}).status_code == 409
    assert owner.post(f"/org/cases/{case_id}/advance", json={"to_step": "check", "outcome": "completed"}).status_code == 422
    r = owner.post(f"/org/cases/{case_id}/advance", json={"to_step": "check", "note": "Đã gọi, khách hẹn mai"})
    assert r.status_code == 200, r.text
    assert owner.post(f"/org/cases/{case_id}/advance", json={"to_step": "done", "outcome": "made_up"}).status_code == 422
    r = owner.post(f"/org/cases/{case_id}/advance", json={"to_step": "done", "outcome": "completed", "amount_minor": 500000})
    assert r.status_code == 200, r.text
    stored = row(cctx, case_id)
    assert stored["status"] == "done" and stored["outcome_code"] == "completed" and stored["outcome_amount_minor"] == 500000
    assert stored["closed_by"] == cctx["owner"] and stored["step_due_at"] is None
    assert [e["kind"] for e in events(cctx, case_id)] == ["created", "step", "closed"]
    assert owner.post(f"/org/cases/{case_id}/advance", json={"to_step": "do"}).status_code == 409
    assert owner.post(f"/org/cases/{case_id}/note", json={"note": "x"}).status_code == 409
    with tenant_transaction(engine(), TenantContext(cctx["a"])) as c, pytest.raises(DBAPIError):
        c.execute(text("UPDATE cases SET status='open', closed_at=NULL, version=version+1 WHERE id=:id"), {"id": case_id})


def test_nc_073_05_overdue_reminds_escalates_then_waits_for_owner(cctx):
    owner = sign_in(cctx)
    case_id = create(owner).json()["id"]
    org = cctx["a"]
    assert org not in cases.due_organizations(engine())
    past = datetime.now(UTC) - timedelta(minutes=1)
    set_due(cctx, case_id, past)
    assert org in cases.due_organizations(engine())
    now = datetime.now(UTC)
    assert cases.run_due(engine(), org, now) == ["reminder"]
    assert cases.run_due(engine(), org, now) == []  # next stage only after the grace period
    later = now + cases.ESCALATION_GRACE + timedelta(minutes=1)
    assert cases.run_due(engine(), org, later) == ["escalate"]
    latest = later + cases.ESCALATION_GRACE + timedelta(minutes=1)
    assert cases.run_due(engine(), org, latest) == ["exception"]
    assert cases.run_due(engine(), org, latest + timedelta(days=5)) == []
    assert row(cctx, case_id)["escalation"] == 3
    assert owner.get("/org/cases?view=exceptions").json()["counts"]["exceptions"] == 1
    assert [e["kind"] for e in events(cctx, case_id)] == ["created", "reminder", "escalate", "exception"]
    # Moving on resets the level.
    assert owner.post(f"/org/cases/{case_id}/advance", json={"to_step": "check"}).status_code == 200
    assert row(cctx, case_id)["escalation"] == 0


def test_nc_073_06_data_check_moves_the_case_and_survives_errors(cctx, monkeypatch):
    calls = []

    def paid(conn, case_row):
        calls.append(case_row["id"])
        assert conn.scalar(text("SELECT count(*) FROM cases")) >= 1  # reads the tenant's own data
        return processes.CheckResult(processes.DONE, "Tiền đã về", "paid", 1200000)

    def broken(conn, case_row):
        conn.execute(text("SELECT * FROM no_such_table"))

    test_process = processes.Process(key="test_paid", version=1, title="Thử kiểm tiền", steps=(
        processes.Step("wait", "Chờ tiền", "finance", "A", timedelta(days=3), (processes.DONE,), check=paid),))
    broken_process = processes.Process(key="test_broken", version=1, title="Thử lỗi", steps=(
        processes.Step("wait", "Chờ", "finance", "A", timedelta(days=3), (processes.DONE,), check=broken),))
    monkeypatch.setitem(processes.REGISTRY, "test_paid", test_process)
    monkeypatch.setitem(processes.REGISTRY, "test_broken", broken_process)
    org = cctx["a"]
    with tenant_transaction(engine(), TenantContext(org)) as c:
        good, created = cases.open_case(c, org, test_process, title="HĐ-1", subject_type="receivable", subject_ref="HĐ-1")
        assert created
        again, created = cases.open_case(c, org, test_process, title="HĐ-1", subject_type="receivable", subject_ref="HĐ-1")
        assert again == good and not created  # one open case per process and subject
        bad, _ = cases.open_case(c, org, broken_process, title="x")
    soon = datetime.now(UTC) + timedelta(hours=2)
    outcomes = cases.run_due(engine(), org, soon)
    assert sorted(outcomes) == ["check_pending", "checked"]
    done = row(cctx, good)
    assert done["status"] == "done" and done["outcome_code"] == "paid" and done["closed_by"] is None
    assert [e["kind"] for e in events(cctx, good)] == ["created", "closed"]
    assert events(cctx, good)[-1]["actor_type"] == "system"
    failing = row(cctx, bad)
    assert failing["status"] == "open" and failing["next_check_at"] > soon
    assert calls == [good]


def test_nc_073_07_assignee_must_be_able_to_work(cctx):
    owner = sign_in(cctx)
    r = create(owner, assignee={"type": "user", "id": str(cctx["viewer"])})
    assert r.status_code == 422 and r.json()["detail"] == "assignee"
    assert create(owner, assignee={"type": "agent", "id": str(uuid4())}).status_code == 422
    case_id = create(owner).json()["id"]
    assert owner.post(f"/org/cases/{case_id}/assign", json={"assignee": {"type": "user", "id": str(cctx["viewer"])}}).status_code == 422
    assert owner.post(f"/org/cases/{case_id}/assign", json={"assignee": {"type": "user", "id": str(cctx["owner"])}}).status_code == 200
    assert create(owner, process="test_paid").status_code == 422  # not a process admins open by hand
    assert create(owner, department="nobody").status_code == 422


def test_nc_073_08_timeline_append_only_and_cases_never_deleted(cctx):
    owner = sign_in(cctx)
    case_id = create(owner).json()["id"]
    assert owner.post(f"/org/cases/{case_id}/note", json={"note": "Gọi lại 0987654321"}).status_code == 200
    assert owner.post(f"/org/cases/{case_id}/cancel", json={"note": "Khách không cần nữa"}).status_code == 200
    assert row(cctx, case_id)["status"] == "cancelled"
    for statement in ("UPDATE case_events SET note='x' WHERE case_id=:id", "DELETE FROM case_events WHERE case_id=:id",
                      "DELETE FROM cases WHERE id=:id"):
        with tenant_transaction(engine(), TenantContext(cctx["a"])) as c, pytest.raises(DBAPIError):
            c.execute(text(statement), {"id": case_id})
    assert all("0987654321" not in e["note"] for e in events(cctx, case_id))


def test_nc_073_09_bad_input(cctx):
    owner = sign_in(cctx)
    assert owner.get("/org/cases?view=everything").status_code == 422
    assert create(owner, due_at=(datetime.now(UTC) - timedelta(hours=1)).isoformat()).status_code == 422
    assert create(owner, title="   ").status_code == 422
    assert create(owner, extra=1).status_code == 422
    assert owner.get(f"/org/cases/{uuid4()}").status_code == 404
    assert owner.post(f"/org/cases/{uuid4()}/advance", json={"to_step": "check"}).status_code == 404


def test_process_definitions_are_consistent():
    for process in processes.REGISTRY.values():
        assert process.first.key in process.by_key
        for step in process.steps:
            assert all(n == processes.DONE or n in process.by_key for n in step.next)
    with pytest.raises(ValueError):
        processes.Process(key="x", version=1, title="x", steps=(processes.Step("a", "a", None, "A", None, ("b",)),))
    with pytest.raises(ValueError):
        processes.Step("a", "a", None, "Z", None, (processes.DONE,))


def test_downgrade_refuses_to_drop_cases(cctx):
    create(sign_in(cctx))
    env = os.environ | {"DATABASE_URL": os.environ["MIGRATION_DATABASE_URL"]}
    here = os.path.dirname(__file__)
    down = subprocess.run(["alembic", "downgrade", "044_postgres_source"], cwd=here, env=env, capture_output=True, text=True,
                          check=False)
    assert down.returncode != 0 and "cases would be lost" in down.stderr
    with cctx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "099_platform_owner_password"
