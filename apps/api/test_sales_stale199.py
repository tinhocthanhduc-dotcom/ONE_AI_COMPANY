"""ONE-199 (A5): sales cases idle while waiting for the owner close by themselves; an owner backlog stops new ones."""
import cases
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)
from test_repurchase085 import case_for, open_due, rctx, seed, shift  # noqa: F401  (fixture)


def age_events(ctx, case_id, days):
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))  # events are append-only for the app
        c.execute(text("UPDATE case_events SET created_at = created_at - make_interval(days => :d) WHERE case_id=:id"),
                  {"d": days, "id": case_id})


def to_owner(ctx, case_id):
    shift(ctx, case_id, escalation=3)


def test_nc_199_01_idle_owner_case_closes_fresh_one_stays(rctx):  # noqa: F811
    ids, _s = seed(rctx)
    assert open_due(rctx) >= 1
    row = case_for(rctx, ids["due"])
    to_owner(rctx, row["id"])
    open_due(rctx)  # events are fresh: stays
    assert case_for(rctx, ids["due"])["status"] == "open"
    age_events(rctx, row["id"], cases.OWNER_IDLE.days + 1)
    open_due(rctx)
    with rctx["admin"].connect() as c:
        closed = c.execute(text("SELECT * FROM cases WHERE id=:id"), {"id": row["id"]}).mappings().one()
        note = c.scalar(text("SELECT note FROM case_events WHERE case_id=:id AND kind='closed'"), {"id": row["id"]})
        meta = c.scalar(text("""SELECT metadata FROM audit_events WHERE organization_id=:a AND action='case.expire'"""),
                        rctx)
    assert (closed["status"], closed["outcome_code"]) == ("done", "not_needed")
    assert "tự đóng" in note
    assert meta == {"process": "repurchase", "count": 1}


def test_nc_199_02_not_at_owner_never_expires(rctx):  # noqa: F811
    ids, _s = seed(rctx)
    open_due(rctx)
    row = case_for(rctx, ids["due"])
    shift(rctx, row["id"], escalation=2)
    age_events(rctx, row["id"], 30)
    open_due(rctx)
    assert case_for(rctx, ids["due"])["status"] == "open"


def test_nc_199_03_owner_backlog_stops_new_cases(rctx, monkeypatch):  # noqa: F811
    ids, _s = seed(rctx)
    monkeypatch.setattr(cases, "OWNER_BACKLOG", 1)
    with rctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        cid = c.scalar(text("""INSERT INTO cases(id, organization_id, process_key, process_version, title, step_key,
            step_started_at, step_due_at, department, status, escalation, created_by, subject_type, subject_ref)
          VALUES (gen_random_uuid(), :a, 'repurchase', 1, 'Khách cũ', 'contact', now(), now() - interval '2 day',
            'sales', 'open', 3, :o, 'customer', gen_random_uuid()::text) RETURNING id"""),
                        {"a": rctx["a"], "o": rctx["owner"]})
        c.execute(text("""INSERT INTO case_events(id, organization_id, case_id, kind, actor_type)
          VALUES (gen_random_uuid(), :a, :c, 'exception', 'system')"""), {"a": rctx["a"], "c": cid})
    assert open_due(rctx) == 0
    assert case_for(rctx, ids["due"]) is None
