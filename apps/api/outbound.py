"""Fenced outbound delivery through an injected channel registry: fakes in tests, SMTP e-mail when the
worker enables it (ONE-042, ADR-0005)."""
from uuid import UUID

import audit
from approvals import OUTBOUND_CHANNELS, channel_held, is_valid
from channels import RejectedDelivery, UnknownDelivery
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction


def _tenant(conn):
    value = conn.scalar(text("SELECT current_setting('app.organization_id', true)"))
    if not value:
        raise ValueError("tenant context required")
    return UUID(value)


def _active(conn, org):
    return conn.scalar(text("SELECT EXISTS(SELECT 1 FROM organizations WHERE id=:id AND status='active' AND deleted_at IS NULL)"), {"id": org})


def _approved(conn, row, channel):
    if row["channel"] != channel.name:
        return None
    approval = conn.execute(text("SELECT * FROM approvals WHERE id=:id"), {"id": row["approval_id"]}).mappings().first()
    if approval is None or OUTBOUND_CHANNELS.get(approval["action_type"]) != row["channel"]:
        return None
    if not conn.scalar(text("SELECT :expires > clock_timestamp()"), {"expires": approval["expires_at"]}):
        return None
    if not is_valid(conn, approval, approval["action_type"], approval["action_payload"]):
        return None
    return approval


def claim(conn, action_id, worker_id, channel, *, lease_seconds=300, retry=False):
    org = _tenant(conn)
    if not isinstance(worker_id, UUID):
        raise TypeError("worker id must be a UUID")
    if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or not 1 <= lease_seconds <= 1800:
        raise ValueError("invalid lease duration")
    mode = "idempotent" if channel.supports_idempotency else ("lookup" if channel.supports_lookup else "no_lookup")
    if retry and mode != "idempotent":
        return None
    if not _active(conn, org):
        return None
    prior = conn.execute(text("SELECT * FROM outbound_actions WHERE id=:id"), {"id": action_id}).mappings().first()
    if prior is None or _approved(conn, prior, channel) is None:
        return None
    if retry:
        conn.execute(text("""UPDATE outbound_actions SET status='failed',last_error_code='uncertain_idempotent',updated_at=clock_timestamp()
          WHERE id=:id AND status='needs_reconciliation' AND last_error_code='lease_expired' AND delivery_mode='idempotent'"""), {"id": action_id})
    expected = "failed" if retry else "pending"
    row = conn.execute(text("""UPDATE outbound_actions SET status='sending',claimed_by=:worker,
      lease_expires_at=clock_timestamp()+(:lease * interval '1 second'),attempts=attempts+1,delivery_mode=coalesce(delivery_mode,:mode),
      last_error_code=NULL,updated_at=clock_timestamp()
      WHERE id=:id AND status=:expected AND (delivery_mode IS NULL OR delivery_mode=:mode)
      AND (:retry=false OR (delivery_mode='idempotent' AND last_error_code='uncertain_idempotent'))
      RETURNING *"""), {"id": action_id, "worker": worker_id, "lease": lease_seconds, "expected": expected, "retry": retry, "mode": mode}).mappings().first()
    if row is None:
        return None
    audit.record(conn, org, "outbound.claim", actor_type="system", target_type="outbound_action", target_id=action_id,
                 metadata={"attempt": row["attempts"], "execution_key": str(row["execution_key"])})
    return dict(row)


def _finish(conn, claimed, status, error=None, message_id=None):
    org = _tenant(conn)
    if not _active(conn, org):
        return False
    row = conn.execute(text("""UPDATE outbound_actions SET status=:status,last_error_code=:error,
      provider_message_id=:message,updated_at=clock_timestamp()
      WHERE id=:id AND status='sending' AND claimed_by=:worker AND attempts=:attempt
      AND lease_expires_at>clock_timestamp() RETURNING id"""),
      {"id": claimed["id"], "worker": claimed["claimed_by"], "attempt": claimed["attempts"],
       "status": status, "error": error, "message": message_id}).first()
    if row is None:
        return False
    audit.record(conn, org, "outbound.result", actor_type="system", target_type="outbound_action", target_id=claimed["id"],
                 metadata={"status": status, "attempt": claimed["attempts"]})
    return True


def recover_expired(conn):
    org = _tenant(conn)
    if not _active(conn, org):
        return 0
    rows = conn.execute(text("""UPDATE outbound_actions SET status='needs_reconciliation',last_error_code='lease_expired',updated_at=clock_timestamp()
      WHERE status='sending' AND (lease_expires_at IS NULL OR lease_expires_at<=clock_timestamp()) RETURNING id,attempts""")).mappings().all()
    for row in rows:
        audit.record(conn, org, "outbound.recover", actor_type="system", target_type="outbound_action", target_id=row["id"],
                     metadata={"status": "needs_reconciliation", "attempt": row["attempts"]})
    return len(rows)


def deliver(engine, org, action_id, worker_id, channel, *, lease_seconds=300, retry=False):
    """Claim transactionally and send only through an injected, trusted channel."""
    with tenant_transaction(engine, TenantContext(org)) as conn:
        claimed = claim(conn, action_id, worker_id, channel, lease_seconds=lease_seconds, retry=retry)
    if claimed is None:
        return "not_claimed"
    with tenant_transaction(engine, TenantContext(org)) as conn:
        # Policy edits use this same per-tenant lock. Keep it through the send
        # (fake or SMTP) so an approval cannot become stale between validation and use.
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('policy:' || :org,0))"), {"org": str(org)})
        current = conn.execute(text("""SELECT * FROM outbound_actions WHERE id=:id AND status='sending'
          AND claimed_by=:worker AND attempts=:attempt AND lease_expires_at>clock_timestamp()"""),
          {"id": action_id, "worker": worker_id, "attempt": claimed["attempts"]}).mappings().first()
        approval = _approved(conn, current, channel) if current and _active(conn, org) else None
        if approval is None:
            if current and _active(conn, org):
                _finish(conn, claimed, "needs_reconciliation", "approval_invalid")
            return "not_sent"
        if channel_held(conn, approval["action_type"], approval["action_payload"]):
            # ONE-203 (ADR-0009 D2.3): approved before an app took the channel (scope channels.public); the app stays
            # the only sender there, so this action ends failed without any call out.
            _finish(conn, claimed, "failed", "app_holds_channel")
            return "failed"
        try:
            message_id = channel.send(claimed["execution_key"], approval["action_payload"])
        except RejectedDelivery as exc:
            result, error, message_id = "failed", exc.code, None
        except Exception as exc:  # noqa: BLE001
            # Unknown failures are always treated as possibly delivered.
            if channel.supports_idempotency:
                result, error = "failed", "uncertain_idempotent"
            else:
                result, error = "needs_reconciliation", "delivery_unknown"
                if isinstance(exc, UnknownDelivery) and channel.supports_lookup:
                    try:
                        observation = channel.lookup(claimed["execution_key"])
                    except Exception:  # noqa: BLE001
                        observation = "unknown"
                    if observation == "sent":
                        result, error = "sent", None
                    elif observation == "confirmed_not_received":
                        result, error = "failed", "not_received"
            message_id = None
        else:
            result, error = "sent", None
        if not _finish(conn, claimed, result, error, message_id):
            return "lease_lost"
    return result


def process_next(engine, org, worker_id, channels, *, lease_seconds=300):
    """Recover expired claims, then process one pending item via an injected registry."""
    with tenant_transaction(engine, TenantContext(org)) as conn:
        if not _active(conn, org):
            return "inactive"
        recover_expired(conn)
        rows = conn.execute(text("""SELECT id,channel,status,last_error_code,attempts FROM outbound_actions
          WHERE status='pending' OR (status='failed' AND last_error_code='uncertain_idempotent' AND attempts<3)
          OR (status='needs_reconciliation' AND last_error_code='lease_expired' AND delivery_mode='idempotent' AND attempts<3)
          ORDER BY created_at,id""")).mappings().all()
    for row in rows:
        channel = channels.get(row["channel"])
        if channel is None:
            continue
        retry = row["status"] != "pending"
        if retry and not channel.supports_idempotency:
            continue
        outcome = deliver(engine, org, row["id"], worker_id, channel, lease_seconds=lease_seconds, retry=retry)
        if outcome != "not_claimed":
            return outcome
    return "idle"
