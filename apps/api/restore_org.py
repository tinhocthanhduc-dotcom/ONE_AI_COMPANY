"""ONE-233 (DATA-CONTRACT §157): a new, suspended organization from a .onebk backup file.

The private backup key never comes to the server (ADR-0008 D8): on their own computer the founder runs
`python backup.py unlock <key-file> <file.onebk>`, which prints a code that opens that one file only.

Every id of the backup gets a new value, wherever it appears, so the copy never collides with the original. Whatever
could act on its own or reach a customer is switched off on the way in (_quiet): two copies of one organization must
never both write to the same people. Sealed keys and consent addresses are bound to the old ids and cannot be opened.
"""
import json
import re
import secrets
from collections import Counter
from datetime import UTC, datetime
from uuid import UUID, uuid4

import backup
import data_sources
import tenant_tables
from sqlalchemy import text

ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
BATCH_ROWS = 500
BATCH_CHARS = 4_000_000
SWITCHES = {"agent_departments"}  # a row means "AI làm thay" is on: the copy starts without, the owner turns it on again
NEVER = tenant_tables.PLATFORM | tenant_tables.PERSON_TABLES | {"organizations", "biz_order_recipients"}


def check(code, f):
    """First reading: the file is whole and of one organization. Returns (first line, set of ids of its rows)."""
    ids, counts, first, end = set(), Counter(), None, None
    for line in backup.open_with_code(code, f):
        if first is None:
            first = line
            if first.get("format") != backup.FORMAT:
                raise backup.BackupError("unknown backup format")
        elif line.get("end"):
            end = line
        else:
            counts[line["t"]] += 1
            if isinstance(line["r"].get("id"), str):
                ids.add(line["r"]["id"])
    if end is None or {k: v for k, v in end["rows"].items() if v} != dict(counts) or counts["organizations"] != 1:
        raise backup.BackupError("rows are missing")
    ids.add(str(UUID(first["organization_id"])))
    return first, ids


def _quiet(table, row, now):
    """The row as it goes in: nothing connected, nothing scheduled, nothing on its way out."""
    status = row.get("status")

    def put(**values):
        row.update({k: v for k, v in values.items() if k in row})

    if table == "data_sources":
        put(verify_code=data_sources.new_verify_code())
        if status != "deleted":
            put(status="failed")  # not read again until the owner asks for it, with a new key
            if row.get("source_ref"):
                put(status="pending_verification", verified_at=None)  # one live organization per sheet or place
    elif table == "channel_connections" and status == "active":
        put(status="deleted", deleted_at=now, secret_ciphertext=None, secret_key_id=None)
    elif table == "connected_apps":
        put(key_hash=secrets.token_hex(32))
        if status == "active":
            put(status="revoked", revoked_at=now)
    elif table == "contact_consents" and status == "granted":
        # Who said no stays as is and is never written to: that goes by the hash. An address that may be written to
        # cannot be opened any more, so the row becomes history and its hash is freed: the owner adds the person again.
        put(status="withdrawn", status_at=now, status_via="owner", address_sealed=None, address_key_id=None, address_hint="",
            label="", address_hash="\\x" + secrets.token_hex(32), erased_at=now, erased_by=row.get("recorded_by"))
    elif table == "agent_schedules" and status == "active":
        put(status="paused", next_run_at=None)
    elif table == "autonomy_rules" and status in ("pending", "active"):
        put(status="rejected" if status == "pending" else "paused", stopped_at=now, stopped_reason="restored")
    elif table == "process_switches":
        put(enabled=False)
    elif table == "outbound_actions" and status in ("pending", "sending", "needs_reconciliation") or (
            table == "outbound_actions" and row.get("last_error_code") == "uncertain_idempotent"):
        # What may have gone out stays "unknown"; the code is one the worker never retries.
        put(status="failed" if status in ("pending", "failed") else "needs_reconciliation", last_error_code="restored",
            claimed_by=None, lease_expires_at=None)
    elif table == "bulk_email_recipients" and status in ("pending", "sending"):
        put(status="skipped", error_code="restored")
    elif table in ("app_outbox", "review_replies") and status in ("queued", "claimed"):
        put(status="cancelled", done_at=now)
    elif table == "app_task_decisions" and status in ("pending", "taken"):
        put(status="failed", finished_at=now, error="restored")
    elif table == "sync_runs" and status in ("queued", "running"):
        put(status="cancelled", finished_at=now, lease_owner=None, lease_expires_at=None)
    elif table == "task_runs" and status == "running":
        put(status="cancelled", finished_at=now)
    elif table == "tasks":
        if row.get("state") in ("ready", "running"):
            put(state="cancelled")
        if row.get("assignee_type") == "agent" and row.get("agent_id") is None:
            put(assignee_type="user", assignee_id=row.get("created_by"))  # older than agents: the rule came later
    elif table == "agent_work" and status in ("working", "checking"):
        put(status="dropped", reason="restored", finished_at=now)
    return row


def _columns(conn):
    """{table: columns that can be written} as this version of ONE has them."""
    found = {}
    for table, column in conn.execute(text("""SELECT c.relname::text, a.attname::text FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped""")):
        found.setdefault(table, set()).add(column)
    for table, column in conn.execute(text("""SELECT c.relname::text, a.attname::text FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
        WHERE n.nspname = 'public' AND a.attgenerated <> ''""")):
        found[table].discard(column)
        found.setdefault("generated:" + table, set()).add(column)
    return found


def _levels(conn):
    """[set of tables] so that every table comes after the tables its foreign keys point to."""
    left = {t: set() for t in conn.execute(text("""SELECT c.relname::text FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')""")).scalars()}
    for child, parent in conn.execute(text("""SELECT a.relname::text, b.relname::text FROM pg_catalog.pg_constraint k
        JOIN pg_catalog.pg_class a ON a.oid = k.conrelid JOIN pg_catalog.pg_class b ON b.oid = k.confrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = a.relnamespace WHERE k.contype = 'f' AND n.nspname = 'public'""")):
        if child != parent:
            left[child].add(parent)
    levels = []
    while left:
        free = {t for t, parents in left.items() if not parents & left.keys()} or set(left)  # a cycle: let the database say
        levels.append(free)
        left = {t: p for t, p in left.items() if t not in free}
    return levels


def restore(conn, session_hash, step, slug, code, f):
    """In the caller's transaction. Returns (new organization id, rows written, [what this version has no place for])."""
    first, ids = check(code, f)
    old, new = first["organization_id"], str(uuid4())
    names = {i: str(uuid4()) for i in ids}
    names[old] = new
    known, levels, now = _columns(conn), _levels(conn), datetime.now(UTC).isoformat()
    here = {str(i) for i in conn.execute(text("SELECT id FROM platform_org_list(:h)"), {"h": session_hash}).scalars()} | {new}
    dropped, written = Counter(), 0
    batch, size, batch_key = [], 0, None

    def flush():
        nonlocal batch, size, written
        if batch:
            written += conn.scalar(text("SELECT platform_restore_rows(:h, :o, :t, CAST(:r AS jsonb))"),
                                   {"h": session_hash, "o": new, "t": batch_key[0], "r": "[" + ",".join(batch) + "]"})
        batch, size = [], 0

    def rows():
        f.seek(0)
        lines = backup.open_with_code(code, f)
        next(lines)
        return ((line["t"], line["r"]) for line in lines if not line.get("end"))

    for table, row in rows():
        if table == "organizations":
            conn.execute(text("SELECT platform_restore_begin(:h, :o, :step, :slug, CAST(:r AS jsonb), :old, :b)"),
                         {"h": session_hash, "o": new, "step": step, "slug": slug, "r": backup.dumps(row), "old": old,
                          "b": first["backup_id"]})
        elif table == "users":  # after the organization, before everything else (admin_app.backup_tables)
            names[row["id"]] = str(conn.scalar(text("SELECT platform_restore_user(:h, :o, CAST(:r AS jsonb))"),
                                               {"h": session_hash, "o": new, "r": backup.dumps(row)}))
        elif table in NEVER or table not in known:
            dropped[table] += 1
    # The file is read once per level of foreign keys, so it never has to fit in memory.
    for level in levels:
        for table, row in rows():
            if table not in level or table in NEVER or table in SWITCHES:
                continue
            for column in [k for k in row if k not in known[table]]:
                if column not in known.get("generated:" + table, ()) and row[column] is not None:
                    dropped[f"{table}.{column}"] += 1
                del row[column]
            row = json.loads(ID.sub(lambda m: names.get(m.group(), m.group()), backup.dumps(_quiet(table, row, now))))
            if table == "ledger_customers" and row.get("client_org_id") not in here:
                row["client_org_id"] = None  # the organization of that customer is gone since the backup
            body, key = backup.dumps(row), (table, tuple(sorted(row)))
            if key != batch_key or len(batch) >= BATCH_ROWS or size >= BATCH_CHARS:
                flush()
                batch_key = key
            batch.append(body)
            size += len(body)
        flush()
    return new, written, [f"{name}: {n} dòng" for name, n in sorted(dropped.items())]
