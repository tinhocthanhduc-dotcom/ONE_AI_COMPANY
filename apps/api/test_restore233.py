"""ONE-233 (DATA-CONTRACT §157): a backup file becomes a new, suspended organization; nothing in it can act or send."""
import io
import json
from uuid import uuid4

import admin_app
import backup
import pytest
import restore_org
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from test_admin169 import admin, client, code, csrf, setup  # noqa: F401  (fixtures)
from test_admin173 import ctx, org_id  # noqa: F401  (fixture)
from test_admin176 import keys, run_backup  # noqa: F401  (fixture)
from test_admin178 import SEEDED, counts, post, rewind, world  # noqa: F401  (fixture)

NEW_SLUG = "admin173-moi"


@pytest.fixture
def saved(world, keys):  # noqa: F811
    """Organization A backed up: its file, the code that opens it, and the private key."""
    engine, a = world["engine"], world["a"]
    with engine.begin() as c:
        c.execute(text("""INSERT INTO process_switches(organization_id, process_key, enabled) VALUES (:o, 'collect', true)
          ON CONFLICT (organization_id, process_key) DO UPDATE SET enabled = true"""), {"o": a})
        c.execute(text("""INSERT INTO agent_departments(organization_id, department, enabled_by)
          SELECT :o, 'sales', user_id FROM memberships WHERE organization_id = :o AND role = 'owner'"""), {"o": a})
        c.execute(text("SET LOCAL session_replication_role = replica"))  # one customer whose organization is gone, one here
        for client_org in (uuid4(), world["b"]):
            c.execute(text("""INSERT INTO ledger_customers(id, organization_id, name, client_org_id, created_by)
              SELECT gen_random_uuid(), :o, 'Khách', :b, user_id FROM memberships WHERE organization_id = :o AND role = 'owner'"""),
                      {"o": a, "b": client_org})
        c.execute(text("SET LOCAL session_replication_role = origin"))
        for status in ("withdrawn", "granted"):
            c.execute(text("""INSERT INTO contact_consents(id, organization_id, channel, address_hash, address_sealed,
                address_key_id, address_hint, label, source, consent_at, evidence, status, status_at, status_via, recorded_by)
              SELECT gen_random_uuid(), :o, 'email', sha256(convert_to(:s, 'UTF8')), decode(repeat('ab', 80), 'hex'),
                repeat('a', 16), 't***@x.vn', 'K', 'form', now(), 'phiếu', :s, CASE WHEN :s = 'withdrawn' THEN now() END,
                CASE WHEN :s = 'withdrawn' THEN 'owner' END, user_id
              FROM memberships WHERE organization_id = :o AND role = 'owner'"""), {"o": a, "s": status})
    assert run_backup(world["client"], a).status_code == 200
    raw = (keys[2] / str(a) / admin_app.backup_files(a)[0]).read_bytes()
    yield {**world, "raw": raw, "unlock": backup.unlock_code(keys[1], io.BytesIO(raw)), "private": keys[1], "folder": keys[2]}
    with engine.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        orgs = c.execute(text("SELECT id FROM organizations WHERE slug LIKE 'admin173-%'")).scalars().all()
        for table in ("contact_consents", "process_switches", "agent_departments", "ledger_customers"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id = ANY(:o)"), {"o": orgs})


def upload(saved, raw=None, totp=None, **fields):
    c = saved["client"]
    data = {"csrf": csrf(c.get("/org/from-backup")), "slug": NEW_SLUG, "unlock": saved["unlock"],
            "code": totp or code(saved["secret"], 1), **fields}
    boundary = "----thu" + uuid4().hex
    parts = "".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in data.items()).encode()
    body = (parts + f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.onebk"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n".encode() + (saved["raw"] if raw is None else raw)
            + f"\r\n--{boundary}--\r\n".encode())
    return c.post("/org/from-backup", content=body, headers={"content-type": f"multipart/form-data; boundary={boundary}"})


def rows(engine, table, org):
    with engine.connect() as c:
        return [r[0] for r in c.execute(text(f"SELECT to_jsonb(t) FROM {table} t WHERE organization_id = :o"), {"o": org})]


def nothing_new(engine):
    with engine.connect() as c:
        return c.scalar(text("SELECT count(*) FROM organizations WHERE slug = :s"), {"s": NEW_SLUG}) == 0


def test_nc_233_01_the_copy_is_whole_new_and_quiet(saved):
    engine, a = saved["engine"], saved["a"]
    before = {t: rows(engine, t, a) for t in SEEDED}
    response = upload(saved)
    assert response.status_code == 200 and "Đã khôi phục" in response.text and "không còn chỗ" not in response.text, response.text
    new = org_id(engine, NEW_SLUG)
    assert counts(engine, new) == counts(engine, a) and {t: rows(engine, t, a) for t in SEEDED} == before
    assert "admin173-moi" in response.text
    with engine.connect() as c:
        org = c.execute(text("SELECT name, status, deleted_at FROM organizations WHERE id = :o"), {"o": new}).one()
        assert org == ("Công ty Thử 173", "suspended", None)
        people = [set(c.execute(text("SELECT user_id FROM memberships WHERE organization_id = :o"), {"o": o}).scalars()) for o in (a, new)]
        assert people[0] == people[1] and len(people[0]) == 2  # the accounts that are still here, not second ones
    old_ids = {r["id"] for t in SEEDED for r in before[t]} | {str(a)}
    for table in (*SEEDED, "agents", "memberships", "audit_events", "policy_versions"):
        for row in rows(engine, table, new):
            assert not any(i in json.dumps(row) for i in old_ids), (table, row)
    assert rows(engine, "app_outbox", new)[0]["status"] == "cancelled"
    assert rows(engine, "connected_apps", new)[0]["status"] == "revoked"
    assert rows(engine, "connected_apps", new)[0]["key_hash"] != before["connected_apps"][0]["key_hash"]
    assert rows(engine, "data_sources", new)[0]["status"] == "failed"
    assert [r["enabled"] for r in rows(engine, "process_switches", new)] == [False]
    assert rows(engine, "agent_departments", new) == []
    assert {r["client_org_id"] for r in rows(engine, "ledger_customers", new)} == {None, str(saved["b"])}
    said_no = {r["address_hash"] for r in rows(engine, "contact_consents", a) if r["status"] == "withdrawn"}
    kept = rows(engine, "contact_consents", new)
    assert {r["status"] for r in kept} == {"withdrawn"} and said_no < {r["address_hash"] for r in kept}
    assert [r["address_sealed"] for r in kept if r["address_hash"] not in said_no] == [None]
    assert rows(engine, "case_events", new)[0]["case_id"] == rows(engine, "cases", new)[0]["id"]


def test_nc_233_02_after_a_purge_people_come_back_without_a_password(saved):
    engine, a, c = saved["engine"], saved["a"], saved["client"]
    assert post(c, a, "delete", "admin173-a", code(saved["secret"], 1)).status_code == 200
    with engine.begin() as db:
        db.execute(text("UPDATE organizations SET deleted_at = now() - interval '31 days' WHERE id = :o"), {"o": a})
    rewind(engine)
    assert post(c, a, "purge", "admin173-a", code(saved["secret"], 1)).status_code in (200, 303)
    rewind(engine)
    response = upload(saved, slug="admin173-a")
    assert response.status_code == 200, response.text
    with engine.connect() as db:
        owner = db.execute(text("""SELECT u.id, u.email FROM users u JOIN memberships m ON m.user_id = u.id
          WHERE m.organization_id = :o AND m.role = 'owner'"""), {"o": org_id(engine, "admin173-a")}).one()
        assert owner.email == "chu@admin173.invalid"
        assert not db.scalar(text("SELECT count(*) FROM user_credentials WHERE user_id = :u"), {"u": owner.id})


def test_nc_233_03_wrong_code_broken_file_taken_slug_leave_nothing(saved, keys):  # noqa: F811
    engine, raw = saved["engine"], saved["raw"]
    other = io.BytesIO()
    writer = backup.Writer(other, keys[0], saved["a"], uuid4())
    writer.line({"format": backup.FORMAT, "organization_id": str(saved["a"])})
    writer.close()
    for change in ({"unlock": "sai"}, {"unlock": "ê"}, {"unlock": backup.unlock_code(keys[1], io.BytesIO(other.getvalue()))},
                   {"raw": raw[:-40]}, {"raw": raw + b"x"}, {"raw": b"khong phai"}, {"slug": "admin173-b"}, {"slug": "A B"}):
        response = upload(saved, **change)
        assert response.status_code == 409 and nothing_new(engine), (change.keys(), response.text)
    assert upload(saved, totp="000000").status_code == 401
    assert upload(saved, csrf="x").status_code in (400, 403) and nothing_new(engine)
    assert client().get("/org/from-backup").status_code == 303
    assert [p.name for p in saved["folder"].iterdir()] == [str(saved["a"])]  # no copy of the upload is left on disk


def forged(saved, public, change):
    out, lines = io.BytesIO(), backup.open_lines(saved["private"], io.BytesIO(saved["raw"]))[1]
    writer = backup.Writer(out, public, saved["a"], uuid4())
    for line in lines:
        writer.line(change(line) or line)
    writer.close()
    raw = out.getvalue()
    return {"raw": raw, "unlock": backup.unlock_code(saved["private"], io.BytesIO(raw))}


def test_nc_233_04_another_version_or_a_foreign_row(saved, keys):  # noqa: F811
    engine = saved["engine"]

    def missing_case(line):
        if line.get("t") == "cases":
            return {**line, "r": {**line["r"], "id": str(uuid4())}}

    def foreign(line):
        if line.get("t") == "goals":
            return {**line, "r": {**line["r"], "organization_id": str(saved["b"])}}

    def newer(line):
        if line.get("t") == "goals":
            return {**line, "r": {**line["r"], "cot_la": 1}}

    def one_row_less(line):
        if line.get("end"):
            return {**line, "rows": {**line["rows"], "goals": line["rows"]["goals"] + 1}}
    assert upload(saved, **forged(saved, keys[0], one_row_less)).status_code == 409 and nothing_new(engine)
    broken = upload(saved, **forged(saved, keys[0], missing_case))
    assert broken.status_code == 409 and "thiếu hoặc không khớp" in broken.text and nothing_new(engine)
    assert upload(saved, **forged(saved, keys[0], foreign)).status_code == 409 and nothing_new(engine)
    response = upload(saved, **forged(saved, keys[0], newer))
    assert response.status_code == 200 and "goals.cot_la: 1 dòng" in response.text


def test_nc_233_05_rows_only_inside_a_restore(saved):
    h = admin_app.digest(saved["client"].cookies[admin_app.SESSION_COOKIE])
    platform = create_engine(admin_app.os.environ["ADMIN_DATABASE_URL"])
    try:
        for call in ("platform_restore_rows(:h, :o, 'goals', '[]')", "platform_restore_user(:h, :o, '{}')"):
            with pytest.raises(DBAPIError, match="restore_not_started"), platform.begin() as c:
                c.execute(text(f"SELECT {call}"), {"h": h, "o": saved["b"]})
        with pytest.raises(DBAPIError, match="invalid table"), platform.begin() as c:
            restore_org.restore(c, h, admin_app.platform_auth.matched_step(saved["secret"], code(saved["secret"], 1)), NEW_SLUG,
                                saved["unlock"], io.BytesIO(saved["raw"]))
            c.execute(text("""SELECT platform_restore_rows(:h, current_setting('app.organization_id')::uuid,
              'platform_admins', '[]')"""), {"h": h})
    finally:
        platform.dispose()


def test_nc_233_06_every_status_that_acts_is_made_quiet():
    now = "2026-12-26T00:00:00+00:00"
    for table, row, want in (
            ("tasks", {"state": "ready", "assignee_type": "agent", "agent_id": "a"}, {"state": "cancelled"}),
            ("tasks", {"state": "done", "assignee_type": "agent", "agent_id": None, "assignee_id": None, "created_by": "u"},
             {"state": "done", "assignee_type": "user", "assignee_id": "u"}),
            ("outbound_actions", {"status": "pending", "last_error_code": None}, {"status": "failed", "last_error_code": "restored"}),
            ("outbound_actions", {"status": "sending", "last_error_code": None},
             {"status": "needs_reconciliation", "last_error_code": "restored"}),
            ("outbound_actions", {"status": "sent", "last_error_code": None}, {"status": "sent", "last_error_code": None}),
            ("outbound_actions", {"status": "failed", "last_error_code": "uncertain_idempotent"},
             {"status": "failed", "last_error_code": "restored"}),
            ("review_replies", {"status": "claimed", "done_at": None}, {"status": "cancelled", "done_at": now}),
            ("bulk_email_recipients", {"status": "sending", "error_code": None}, {"status": "skipped", "error_code": "restored"}),
            ("app_task_decisions", {"status": "taken", "error": None}, {"status": "failed", "error": "restored"}),
            ("sync_runs", {"status": "running", "lease_owner": "w"}, {"status": "cancelled", "lease_owner": None}),
            ("task_runs", {"status": "running", "finished_at": None}, {"status": "cancelled", "finished_at": now}),
            ("agent_work", {"status": "checking", "reason": None}, {"status": "dropped", "reason": "restored"}),
            ("agent_schedules", {"status": "active", "next_run_at": now}, {"status": "paused", "next_run_at": None}),
            ("autonomy_rules", {"status": "active", "stopped_at": None}, {"status": "paused", "stopped_at": now}),
            ("channel_connections", {"status": "active", "secret_ciphertext": "x"}, {"status": "deleted", "secret_ciphertext": None}),
            ("data_sources", {"status": "active", "source_ref": "s", "verified_at": now},
             {"status": "pending_verification", "verified_at": None})):
        got = restore_org._quiet(table, dict(row), now)
        assert {k: got[k] for k in want} == want and set(got) == set(row), table


def test_nc_233_07_unlock_on_the_command_line(saved, tmp_path, capsys):
    key, file = tmp_path / "khoa.txt", tmp_path / "a.onebk"
    key.write_text(f"ONE_BACKUP_PRIVATE_KEY={saved['private']}\n")
    file.write_bytes(saved["raw"])
    assert backup.main(["unlock", str(key), str(file)]) == 0
    out = capsys.readouterr().out
    assert out.strip().splitlines()[-1] == saved["unlock"] and saved["private"] not in out
