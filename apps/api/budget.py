"""Transactional budget reservations. Call with a tenant-scoped transaction."""
from uuid import uuid4

import audit
import plans
from sqlalchemy import text


def _tenant(conn, org):
    current = conn.scalar(text("SELECT current_setting('app.organization_id', true)"))
    if current != str(org):
        raise ValueError("tenant mismatch")


def _amount(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("amount must be a nonnegative integer")


def _lock_call(conn, org, call):
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"), {"key": f"budget:{org}:{call}"})


def _ledger(conn, org, row, kind, amount, tokens_in=None, tokens_out=None):
    conn.execute(text("""INSERT INTO usage_ledger(id,organization_id,task_run_id,call_id,provider,model,kind,amount_minor,tokens_in,tokens_out)
        VALUES (:id,:org,:run,:call,:provider,:model,:kind,:amount,:tin,:tout)"""),
        {"id": uuid4(), "org": org, "run": row["task_run_id"], "call": row["call_id"],
         "provider": row["provider"], "model": row["model"], "kind": kind,
         "amount": amount, "tin": tokens_in, "tout": tokens_out})


def _budget_instant(conn):
    # PostgreSQL transaction time remains stable throughout the reservation.
    return conn.scalar(text("SELECT now()"))


def available(conn, org, agent_id):
    """True when a run of this agent could reserve now: same scopes and periods as reserve, none overrun or used up.

    Read-only pre-check for the scheduler (ONE-039); reserve stays the authority for each call.
    """
    _tenant(conn, org)
    agent = conn.execute(text("SELECT business_unit_id FROM agents WHERE id=:id AND status='active'"), {"id": agent_id}).mappings().first()
    if agent is None:
        return False
    scopes = [("org", org)]
    if agent["business_unit_id"] is not None:
        scopes.append(("business_unit", agent["business_unit_id"]))
    scopes.append(("agent", agent_id))
    instant = _budget_instant(conn)
    for scope, scope_id in scopes:
        rows = conn.execute(text("""SELECT limit_minor,reserved_minor,spent_minor,overrun_at FROM budget_accounts
          WHERE scope=:scope AND scope_id=:scope_id
          AND ((period='day' AND period_start=(CAST(:instant AS timestamptz) AT TIME ZONE 'Asia/Ho_Chi_Minh')::date)
          OR (period='month' AND period_start=date_trunc('month',CAST(:instant AS timestamptz) AT TIME ZONE 'Asia/Ho_Chi_Minh')::date))"""),
          {"scope": scope, "scope_id": scope_id, "instant": instant}).mappings().all()
        if not rows or any(a["overrun_at"] is not None or a["reserved_minor"] + a["spent_minor"] >= a["limit_minor"] for a in rows):
            return False
    return plans.runs_left(conn)  # ONE-232: a plan without runs left is a budget that is used up


def reserve(conn, org, agent_id, call_id, amount, task_run_id, provider, model):
    _tenant(conn, org)
    _amount(amount)
    _lock_call(conn, org, call_id)
    existing = conn.execute(text("SELECT * FROM usage_ledger WHERE call_id=:id AND kind='reserve'"), {"id": call_id}).mappings().first()
    if existing:
        raise ValueError("call already reserved")
    agent = conn.execute(text("SELECT business_unit_id FROM agents WHERE id=:id AND status='active'"), {"id": agent_id}).mappings().first()
    if agent is None or not conn.scalar(text("SELECT EXISTS (SELECT 1 FROM task_runs WHERE id=:id AND status='running')"), {"id": task_run_id}):
        return False
    scopes = [("org", org)]
    if agent["business_unit_id"] is not None:
        scopes.append(("business_unit", agent["business_unit_id"]))
    scopes.append(("agent", agent_id))
    accounts = []
    instant = _budget_instant(conn)
    for scope, scope_id in scopes:
        rows = conn.execute(text("""SELECT * FROM budget_accounts WHERE scope=:scope AND scope_id=:scope_id
          AND ((period='day' AND period_start=(CAST(:instant AS timestamptz) AT TIME ZONE 'Asia/Ho_Chi_Minh')::date)
          OR (period='month' AND period_start=date_trunc('month',CAST(:instant AS timestamptz) AT TIME ZONE 'Asia/Ho_Chi_Minh')::date))
          ORDER BY id FOR UPDATE"""), {"scope": scope, "scope_id": scope_id, "instant": instant}).mappings().all()
        if not rows:
            return False
        accounts.extend(rows)
    if any(a["overrun_at"] is not None or a["reserved_minor"] + a["spent_minor"] + amount > a["limit_minor"] for a in accounts):
        return False
    if not plans.run_allowed(conn, task_run_id):  # ONE-232; the locked accounts make one organization's runs count one by one
        return False
    row = {"task_run_id": task_run_id, "call_id": call_id, "provider": provider, "model": model}
    _ledger(conn, org, row, "reserve", amount)
    for account in accounts:
        conn.execute(text("UPDATE budget_accounts SET reserved_minor=reserved_minor+:amount,updated_at=now() WHERE id=:id"), {"amount": amount, "id": account["id"]})
        conn.execute(text("INSERT INTO budget_reservations(id,organization_id,call_id,budget_account_id,amount_minor) VALUES (:id,:org,:call,:account,:amount)"),
                     {"id": uuid4(), "org": org, "call": call_id, "account": account["id"], "amount": amount})
    audit.record(conn, org, "budget.reserve", actor_type="system", target_type="task_run", target_id=task_run_id,
                 metadata={"call_id": str(call_id), "amount_minor": amount})
    return True


def reconcile(conn, org, call_id, actual, tokens_in=None, tokens_out=None):
    _tenant(conn, org)
    _amount(actual)
    for token in (tokens_in, tokens_out):
        if token is not None:
            _amount(token)
    _lock_call(conn, org, call_id)
    row = conn.execute(text("SELECT * FROM usage_ledger WHERE call_id=:id AND kind='reserve'"), {"id": call_id}).mappings().first()
    if row is None:
        raise ValueError("unknown reservation")
    if conn.scalar(text("SELECT EXISTS(SELECT 1 FROM usage_ledger WHERE call_id=:id AND kind IN ('actual','release'))"), {"id": call_id}):
        return False
    accounts = conn.execute(text("""SELECT b.*,r.amount_minor AS held FROM budget_reservations r
       JOIN budget_accounts b ON b.organization_id=r.organization_id AND b.id=r.budget_account_id
       WHERE r.call_id=:id ORDER BY CASE b.scope WHEN 'org' THEN 0 WHEN 'business_unit' THEN 1 ELSE 2 END,b.id FOR UPDATE OF b"""), {"id": call_id}).mappings().all()
    if not accounts or any(a["held"] != row["amount_minor"] or a["reserved_minor"] < a["held"] for a in accounts):
        raise ValueError("invalid reservation snapshot")
    for account in accounts:
        result = conn.execute(text("""UPDATE budget_accounts SET reserved_minor=reserved_minor-:held,spent_minor=spent_minor+:actual,
          overrun_at=CASE WHEN spent_minor+:actual>limit_minor THEN coalesce(overrun_at,now()) ELSE overrun_at END,
          updated_at=now() WHERE id=:id RETURNING spent_minor,limit_minor"""),
          {"held": account["held"], "actual": actual, "id": account["id"]}).mappings().one()
        if result["spent_minor"] > result["limit_minor"] and account["overrun_at"] is None:
            audit.record(conn, org, "budget.overrun", actor_type="system", target_type="budget_account", target_id=account["id"], metadata={"call_id": str(call_id)})
    _ledger(conn, org, row, "actual", actual, tokens_in, tokens_out)
    _ledger(conn, org, row, "release", row["amount_minor"])
    audit.record(conn, org, "budget.reconcile", actor_type="system", target_type="task_run", target_id=row["task_run_id"],
                 metadata={"call_id": str(call_id), "actual_minor": actual})
    return True


def mark_usage_unknown(conn, org, call_id):
    _tenant(conn, org)
    _lock_call(conn, org, call_id)
    row = conn.execute(text("SELECT * FROM usage_ledger WHERE call_id=:id AND kind='reserve'"), {"id": call_id}).mappings().first()
    if row is None or conn.scalar(text("SELECT EXISTS(SELECT 1 FROM usage_ledger WHERE call_id=:id AND kind='release')"), {"id": call_id}):
        raise ValueError("no outstanding reservation")
    task_id = conn.scalar(text("SELECT task_id FROM task_runs WHERE id=:id"), {"id": row["task_run_id"]})
    task = conn.execute(text("SELECT state FROM tasks WHERE id=:id FOR UPDATE"), {"id": task_id}).mappings().first()
    if task is None or task["state"] != "running":
        return False
    valid = conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM task_runs WHERE id=:id AND status='running'
      AND lease_expires_at>clock_timestamp() AND deadline_at>clock_timestamp())"""), {"id": row["task_run_id"]})
    if not valid:
        return False
    conn.execute(text("UPDATE tasks SET state='blocked',version=version+1,updated_at=clock_timestamp() WHERE id=:id"), {"id": task_id})
    updated = conn.execute(text("""UPDATE task_runs SET status='failed',error_code='usage_unknown',finished_at=clock_timestamp()
      WHERE id=:id AND status='running' AND lease_expires_at>clock_timestamp() AND deadline_at>clock_timestamp() RETURNING id"""), {"id": row["task_run_id"]}).first()
    if not updated:
        raise RuntimeError("lease expired during usage handling")
    audit.record(conn, org, "task.transition", actor_type="system", target_type="task", target_id=task_id,
                 metadata={"from": "running", "to": "blocked", "reason": "usage_unknown"})
    audit.record(conn, org, "budget.usage_unknown", actor_type="system", target_type="task_run", target_id=row["task_run_id"], metadata={"call_id": str(call_id)})
    return True


def sweep_stale(conn, org, older_than):
    _tenant(conn, org)
    rows = conn.execute(text("""SELECT * FROM usage_ledger r WHERE kind='reserve' AND created_at<:cutoff
      AND NOT EXISTS(SELECT 1 FROM usage_ledger x WHERE x.organization_id=r.organization_id AND x.call_id=r.call_id AND x.kind IN ('actual','release')) ORDER BY r.call_id"""), {"cutoff": older_than}).mappings().all()
    count = 0
    for row in rows:
        _lock_call(conn, org, row["call_id"])
        if conn.scalar(text("SELECT EXISTS(SELECT 1 FROM usage_ledger WHERE call_id=:id AND kind IN ('actual','release'))"), {"id": row["call_id"]}):
            continue
        already_flagged = conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM audit_events
          WHERE organization_id=:org AND action='budget.stale_reserve' AND metadata->>'call_id'=:call)"""),
          {"org": org, "call": str(row["call_id"])})
        if already_flagged:
            continue
        audit.record(conn, org, "budget.stale_reserve", actor_type="system", target_type="task_run", target_id=row["task_run_id"], metadata={"call_id": str(row["call_id"])})
        count += 1
    return count


def check_consistency(conn, org):
    _tenant(conn, org)
    return [dict(row) for row in conn.execute(text("""SELECT b.id,b.reserved_minor,b.spent_minor,
      coalesce(sum(CASE WHEN rel.id IS NULL THEN r.amount_minor ELSE 0 END),0) AS expected_reserved,
      coalesce(sum(act.amount_minor),0) AS expected_spent
      FROM budget_accounts b LEFT JOIN budget_reservations r ON r.budget_account_id=b.id AND r.organization_id=b.organization_id
      LEFT JOIN usage_ledger rel ON rel.organization_id=r.organization_id AND rel.call_id=r.call_id AND rel.kind='release'
      LEFT JOIN usage_ledger act ON act.organization_id=r.organization_id AND act.call_id=r.call_id AND act.kind='actual'
      GROUP BY b.id HAVING b.reserved_minor<>coalesce(sum(CASE WHEN rel.id IS NULL THEN r.amount_minor ELSE 0 END),0)
      OR b.spent_minor<>coalesce(sum(act.amount_minor),0)""")).mappings()]
