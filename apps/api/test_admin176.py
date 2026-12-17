"""ONE-176 (ADR-0008 PR 4, D8): encrypted backup of one organization from the platform admin page."""
import io
import os
from uuid import uuid4

import admin_app
import backup
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from test_admin169 import EMAIL, admin, client, code, csrf, login, setup  # noqa: F401  (fixtures)
from test_admin173 import create, ctx, org_id  # noqa: F401  (fixture)

NEW = ("platform_backup_begin(bytea,uuid)", "platform_backup_rows(bytea,uuid,text)")


@pytest.fixture
def keys(tmp_path, monkeypatch):
    public, private = backup.generate_keypair()
    monkeypatch.setenv("ONE_BACKUP_PUBLIC_KEY", public)
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    return public, private, tmp_path


def signed_in_with_org(ctx):  # noqa: F811
    c = client()
    assert login(c, totp=code(ctx["secret"])).status_code == 303
    assert create(c).status_code == 200
    return c, org_id(ctx["engine"], "admin173-a")


def run_backup(c, org):
    return c.post(f"/org/{org}/backup", data={"csrf": csrf(c.get(f"/org/{org}"))})


def read(private, path):
    with open(path, "rb") as f:
        header, lines = backup.open_lines(private, f)
        return header, list(lines)


def test_nc_176_01_only_the_platform_role(ctx):  # noqa: F811
    with ctx["engine"].connect() as c:
        for fn in NEW:
            assert c.scalar(text("SELECT has_function_privilege('one_platform', :f, 'EXECUTE')"), {"f": fn})
            for role in ("one_app", "one_auth"):
                assert not c.scalar(text("SELECT has_function_privilege(:r, :f, 'EXECUTE')"), {"r": role, "f": fn})
    app = create_engine(os.environ["DATABASE_URL"])
    try:
        with pytest.raises(DBAPIError, match="permission denied"), app.connect() as c:
            c.execute(text("SELECT * FROM platform_backup_rows(:h, :o, 'cases')"), {"h": b"\x00" * 32, "o": ctx["org"]})
    finally:
        app.dispose()


def test_nc_176_02_backup_round_trip_without_secrets(ctx, keys):  # noqa: F811
    _, private, folder = keys
    c, org = signed_in_with_org(ctx)
    response = run_backup(c, org)
    assert response.status_code == 200 and "Đã sao lưu" in response.text
    files = admin_app.backup_files(org)
    assert len(files) == 1 and files[0].startswith("admin173-a-")
    path = folder / str(org) / files[0]
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    raw = path.read_bytes()
    assert b"admin173" not in raw and b"chu@admin173.invalid" not in raw
    header, lines = read(private, path)
    assert header["o"] == str(org)
    first, last = lines[0], lines[-1]
    assert first["format"] == backup.FORMAT and first["organization_id"] == str(org)
    tables = {line["t"] for line in lines[1:-1]}
    assert {"organizations", "users", "memberships", "agents", "business_profiles", "policy_versions"} <= tables
    assert not {"user_credentials", "sessions", "biz_order_recipients"} & set(first["tables"])
    assert not any(t.startswith("platform_") for t in first["tables"])
    rows = [line["r"] for line in lines[1:-1]]
    assert all(r.get("organization_id", r.get("id")) == str(org) for line in lines[1:-1] if line["t"] not in ("users",)
               for r in [line["r"]])
    user = next(line["r"] for line in lines if line.get("t") == "users")
    assert user["email"] == "chu@admin173.invalid" and set(user) == {"id", "email", "display_name", "status", "created_at"}
    assert "argon2" not in str(rows)
    assert last["end"] is True and sum(last["rows"].values()) == len(lines) - 2
    # Downloadable by the signed-in admin only, by exact name.
    download = c.get(f"/org/{org}/backups/{files[0]}")
    assert download.status_code == 200 and download.content == raw
    assert c.get(f"/org/{org}/backups/..%2F..%2Fetc%2Fpasswd").status_code == 404
    assert client().get(f"/org/{org}/backups/{files[0]}").status_code == 303
    with ctx["engine"].connect() as db:
        assert db.scalar(text("SELECT count(*) FROM platform_audit_events WHERE action='platform.backup' AND organization_id=:o"),
                         {"o": org}) == 1
        assert db.scalar(text("SELECT count(*) FROM audit_events WHERE action='org.backup' AND organization_id=:o"), {"o": org}) == 1


def test_nc_176_03_wrong_key_or_tampered_file_refused(ctx, keys):  # noqa: F811
    _, private, folder = keys
    c, org = signed_in_with_org(ctx)
    run_backup(c, org)
    path = folder / str(org) / admin_app.backup_files(org)[0]
    raw = path.read_bytes()
    _, other = backup.generate_keypair()
    with pytest.raises(backup.BackupError):
        read(other, path)
    for broken in (raw[:-1], raw[:-30], raw[:-10] + bytes(10), raw + b"x"):
        with pytest.raises(backup.BackupError):
            _, lines = backup.open_lines(private, io.BytesIO(broken))
            list(lines)


def test_nc_176_04_rows_need_a_begun_backup_and_a_real_table(ctx):  # noqa: F811
    c, org = signed_in_with_org(ctx)
    h = admin_app.digest(c.cookies[admin_app.SESSION_COOKIE])
    ctx = {**ctx, "org": org}
    with pytest.raises(DBAPIError, match="platform:backup_not_started"), ctx["engine"].begin() as c:
        c.execute(text("SET LOCAL ROLE one_platform"))
        c.execute(text("SELECT * FROM platform_backup_rows(:h, :o, 'cases')"), {"h": h, "o": ctx["org"]})
    with ctx["engine"].begin() as c:
        c.execute(text("SET LOCAL ROLE one_platform"))
        c.execute(text("SELECT * FROM platform_backup_begin(:h, :o)"), {"h": h, "o": ctx["org"]})
    for table in ("user_credentials", "sessions", "platform_admins", "platform_audit_events", "biz_order_recipients",
                  "pg_authid", "cases; DROP TABLE cases", "no_such_table"):
        with pytest.raises(DBAPIError, match="platform:invalid table"), ctx["engine"].begin() as c:
            c.execute(text("SET LOCAL ROLE one_platform"))
            c.execute(text("SELECT * FROM platform_backup_rows(:h, :o, :t)"), {"h": h, "o": ctx["org"], "t": table})
    with pytest.raises(DBAPIError, match="platform:session"), ctx["engine"].begin() as c:
        c.execute(text("SET LOCAL ROLE one_platform"))
        c.execute(text("SELECT * FROM platform_backup_begin(:h, :o)"), {"h": b"\x00" * 32, "o": ctx["org"]})
    with pytest.raises(DBAPIError, match="platform:not_found"), ctx["engine"].begin() as c:
        c.execute(text("SET LOCAL ROLE one_platform"))
        c.execute(text("SELECT * FROM platform_backup_begin(:h, :o)"), {"h": h, "o": uuid4()})


def test_nc_176_05_keeps_ten_and_needs_the_key(ctx, keys, monkeypatch):  # noqa: F811
    _, _, folder = keys
    c, org = signed_in_with_org(ctx)
    target = folder / str(org)
    target.mkdir()
    for i in range(12):
        (target / f"admin173-a-202601{i + 1:02d}-000000-{i:08x}.onebk").write_bytes(b"old")
    assert run_backup(c, org).status_code == 200
    files = admin_app.backup_files(org)
    assert len(files) == 10 and not (target / "admin173-a-20260101-000000-00000000.onebk").exists()
    monkeypatch.delenv("ONE_BACKUP_PUBLIC_KEY")
    response = run_backup(c, org)
    assert response.status_code == 503 and "ONE_BACKUP_PUBLIC_KEY" in response.text


def test_nc_176_06_daily_cap(ctx, keys):  # noqa: F811
    c, org = signed_in_with_org(ctx)
    with ctx["engine"].begin() as db:
        admin_id = db.scalar(text("SELECT id FROM platform_admins WHERE email=:e"), {"e": EMAIL})
        for _ in range(20):
            db.execute(text("INSERT INTO platform_audit_events(admin_id, action, organization_id, metadata) "
                            "VALUES (:a, 'platform.backup', :o, '{}')"), {"a": admin_id, "o": org})
    response = run_backup(c, org)
    assert response.status_code == 409 and "giới hạn" in response.text
    assert admin_app.backup_files(org) == []


def test_nc_176_07_cli_open(keys, tmp_path, capsys):
    public, private, _ = keys
    key_file = tmp_path / "key.txt"
    key_file.write_text(f"ONE_BACKUP_PUBLIC_KEY={public}\nONE_BACKUP_PRIVATE_KEY={private}\n")
    buf = io.BytesIO()
    w = backup.Writer(buf, public, uuid4(), uuid4())
    for i in range(3000):
        w.line({"t": "cases", "r": {"i": i, "pad": os.urandom(300).hex()}})
    w.close()
    assert w.index > 1  # several chunks
    src = tmp_path / "b.onebk"
    src.write_bytes(buf.getvalue())
    assert backup.main(["open", str(key_file), str(src), str(tmp_path / "out.jsonl")]) == 0
    assert len((tmp_path / "out.jsonl").read_text().splitlines()) == 3000
    src.write_bytes(buf.getvalue()[:-5])
    assert backup.main(["open", str(key_file), str(src), str(tmp_path / "bad.jsonl")]) == 2
    assert not (tmp_path / "bad.jsonl").exists()


def frames(raw):
    """(prefix, [frames]) of a backup file: the magic + sealed header, then each length-prefixed chunk."""
    size = int.from_bytes(raw[len(backup.MAGIC):len(backup.MAGIC) + 2], "big")
    at = len(backup.MAGIC) + 2 + size
    prefix, out = raw[:at], []
    while at < len(raw):
        n = int.from_bytes(raw[at:at + 4], "big")
        out.append(raw[at:at + 4 + n])
        at += 4 + n
    return prefix, out


def test_nc_176_08_chunk_order_and_last_chunk(monkeypatch):
    """Review #373 Low: a reordered or dropped chunk is refused, not silently skipped."""
    public, private = backup.generate_keypair()
    monkeypatch.setattr(backup, "CHUNK", 64)
    buf = io.BytesIO()
    w = backup.Writer(buf, public, uuid4(), uuid4())
    for i in range(200):
        w.line({"t": "cases", "r": {"i": i, "pad": os.urandom(20).hex()}})
    w.close()
    prefix, parts = frames(buf.getvalue())
    assert len(parts) > 3
    cases = {"chunks out of order": prefix + parts[1] + parts[0] + b"".join(parts[2:]),
             "no last chunk": prefix + b"".join(parts[:-1]),
             "out of order": prefix + parts[0] + b"".join(parts[2:])}
    for reason, broken in cases.items():
        with pytest.raises(backup.BackupError, match=reason):
            list(backup.open_lines(private, io.BytesIO(broken))[1])
    assert len(list(backup.open_lines(private, io.BytesIO(buf.getvalue()))[1])) == 200


def test_nc_176_09_download_only_listed_names(ctx, keys):  # noqa: F811
    c, org = signed_in_with_org(ctx)
    run_backup(c, org)
    name = admin_app.backup_files(org)[0]
    assert c.get(f"/org/{org}/backups/admin173-a-20260101-000000-00000000.onebk").status_code == 404
    assert c.get(f"/org/{org}/backups/{name}.part").status_code == 404
    assert c.get(f"/org/{ctx['org']}/backups/{name}").status_code == 404  # another organization's folder
