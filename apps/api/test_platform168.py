"""ONE-168 (ADR-0008 PR 2): platform administrators, their role and sessions, and the table groups."""
import base64
import os
import re
import secrets
import time
from uuid import uuid4

import platform_admin
import platform_auth
import provision_platform
import pytest
import tenant_tables
from argon2 import PasswordHasher
from main import digest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

PLATFORM_PASSWORD = "local_platform_only"
ADMIN_PASSWORD = "quan-tri-nen-tang-1"
FUNCTIONS = ("platform_login_lookup(text)", "platform_login_failed(uuid)", "platform_session_issue(bytea,uuid,bigint)",
             "platform_session_lookup(bytea)", "platform_session_revoke(bytea)", "platform_org_list(bytea)",
             # ONE-173
             "platform_org_create(bytea,text,text,text,text,text,bigint,jsonb,jsonb,text[])",
             "platform_org_rename(bytea,uuid,text)", "platform_org_set_status(bytea,uuid,text,text)",
             # ONE-174
             "platform_org_owners(bytea,uuid)", "platform_owner_password_set(bytea,uuid,uuid,text,bigint,text)",
             # ONE-176
             "platform_backup_begin(bytea,uuid)", "platform_backup_rows(bytea,uuid,text)",
             # ONE-177
             "platform_org_reset(bytea,uuid,text,bigint)",
             # ONE-178
             "platform_org_delete(bytea,uuid,text,bigint)", "platform_org_restore(bytea,uuid,text)",
             "platform_org_purge(bytea,uuid,text,bigint)",
             # ONE-232
             "platform_org_plan(bytea,uuid)", "platform_org_set_plan(bytea,uuid,text,integer,integer)",
             # ONE-233
             "platform_restore_begin(bytea,uuid,bigint,text,jsonb,uuid,uuid)", "platform_restore_user(bytea,uuid,jsonb)",
             "platform_restore_rows(bytea,uuid,text,jsonb)")


@pytest.fixture
def admin():
    engine = create_engine(os.environ["TEST_ADMIN_DATABASE_URL"])
    yield engine
    with engine.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))  # append-only triggers off for teardown only
        ids = c.execute(text("SELECT id FROM platform_admins WHERE email LIKE '%@platform168.invalid'")).scalars().all()
        if ids:
            c.execute(text("DELETE FROM platform_audit_events WHERE admin_id = ANY(:i)"), {"i": ids})
            c.execute(text("DELETE FROM platform_sessions WHERE admin_id = ANY(:i)"), {"i": ids})
            c.execute(text("DELETE FROM platform_admins WHERE id = ANY(:i)"), {"i": ids})
    engine.dispose()


@pytest.fixture
def platform(admin):
    provision_platform.provision(admin, PLATFORM_PASSWORD)
    url = make_url(os.environ["DATABASE_URL"]).set(username="one_platform", password=PLATFORM_PASSWORD)
    engine = create_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def key():
    return base64.b64decode(platform_auth.new_key())


def step(delta=0):
    """A TOTP step the database accepts (ONE-169: within one step of now, newer than the last one used)."""
    return int(time.time() // 30) + delta


def make_admin(admin, key, email="chu@platform168.invalid"):
    admin_id, uri = platform_admin.add(admin, email=email, name="Chủ ONE", password=ADMIN_PASSWORD, key=key)
    return admin_id, uri


def test_nc_168_01_application_roles_have_nothing(platform):
    """one_app, one_sync, one_auth: no privilege on platform tables or functions. one_platform: no table at all."""
    with platform.connect() as c:
        roles = [r for r in ("one_app", "one_sync", "one_auth")
                 if c.scalar(text("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname=:r)"), {"r": r})]
        assert "one_app" in roles
        for role in roles:
            for table in ("platform_admins", "platform_sessions", "platform_audit_events"):
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    assert not c.scalar(text("SELECT has_table_privilege(:r, :t, :p)"),
                                        {"r": role, "t": table, "p": privilege}), (role, table, privilege)
            for fn in FUNCTIONS:
                assert not c.scalar(text("SELECT has_function_privilege(:r, :f, 'EXECUTE')"), {"r": role, "f": fn})
        assert c.execute(text("SELECT rolsuper, rolbypassrls, rolcreaterole FROM pg_roles WHERE rolname='one_platform'")).one() == (False, False, False)
        tables = c.execute(text("""SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
          WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v')""")).scalars().all()
        for table in tables:
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert not c.scalar(text("SELECT has_table_privilege('one_platform', :t, :p)"),
                                    {"t": f"public.{table}", "p": privilege}), (table, privilege)
        granted = c.execute(text("""SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
          WHERE n.nspname = 'public' AND has_function_privilege('one_platform', p.oid, 'EXECUTE')
            AND NOT EXISTS (SELECT 1 FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a WHERE a.grantee = 0)""")).scalars().all()
        assert sorted(g.replace(" ", "") for g in granted) == sorted(FUNCTIONS)
    with pytest.raises(DBAPIError, match="permission denied"), platform.connect() as c:
        c.execute(text("SELECT count(*) FROM organizations"))
    app = create_engine(os.environ["DATABASE_URL"])
    try:
        with pytest.raises(DBAPIError, match="permission denied"), app.connect() as c:
            c.execute(text("SELECT * FROM platform_login_lookup('x')"))
    finally:
        app.dispose()


def test_nc_168_02_login_session_lookup_revoke(admin, platform, key):
    admin_id, uri = make_admin(admin, key)
    assert uri.startswith("otpauth://totp/") and "secret=" in uri
    with platform.begin() as c:
        row = c.execute(text("SELECT * FROM platform_login_lookup(' CHU@platform168.invalid ')")).one()
    assert row.admin_id == admin_id and PasswordHasher().verify(row.password_hash, ADMIN_PASSWORD)
    secret = platform_auth.open_secret(key, admin_id, row.totp_ciphertext)
    assert base64.b32encode(secret).decode().rstrip("=") in uri
    token = secrets.token_urlsafe(32)
    with platform.begin() as c:
        c.execute(text("SELECT platform_session_issue(:h, :a, :s)"), {"h": digest(token), "a": admin_id, "s": step()})
        me = c.execute(text("SELECT * FROM platform_session_lookup(:h)"), {"h": digest(token)}).one()
        assert me.email == "chu@platform168.invalid"
        orgs = c.execute(text("SELECT * FROM platform_org_list(:h)"), {"h": digest(token)}).mappings().all()
        assert isinstance(orgs, list)
        assert c.scalar(text("SELECT platform_session_revoke(:h)"), {"h": digest(token)}) is True
        assert c.execute(text("SELECT * FROM platform_session_lookup(:h)"), {"h": digest(token)}).first() is None
    with pytest.raises(DBAPIError, match="platform:session"), platform.begin() as c:
        c.execute(text("SELECT * FROM platform_org_list(:h)"), {"h": digest(token)})
    with pytest.raises(DBAPIError, match="platform:session"), platform.begin() as c:
        c.execute(text("SELECT * FROM platform_org_list(:h)"), {"h": digest("made-up")})
    with admin.connect() as c:
        actions = c.execute(text("SELECT action FROM platform_audit_events WHERE admin_id=:a ORDER BY created_at"),
                            {"a": admin_id}).scalars().all()
    assert actions == ["platform.admin_add", "platform.login", "platform.logout"]
    # An organization session is not a platform session.
    with admin.connect() as c:
        tenant_hash = c.scalar(text("SELECT token_hash FROM sessions LIMIT 1"))
    if tenant_hash is not None:
        with pytest.raises(DBAPIError, match="platform:session"), platform.begin() as c:
            c.execute(text("SELECT * FROM platform_org_list(:h)"), {"h": tenant_hash})


def test_nc_168_03_lockout_suspend_and_expiry(admin, platform, key):
    admin_id, _ = make_admin(admin, key)
    for _ in range(5):
        with platform.begin() as c:
            c.execute(text("SELECT platform_login_failed(:a)"), {"a": admin_id})
    with platform.begin() as c:
        assert c.execute(text("SELECT * FROM platform_login_lookup('chu@platform168.invalid')")).first() is None
    with pytest.raises(DBAPIError, match="platform:admin"), platform.begin() as c:
        c.execute(text("SELECT platform_session_issue(:h, :a, :s)"), {"h": digest("t1"), "a": admin_id, "s": step()})
    with admin.begin() as c:
        c.execute(text("UPDATE platform_admins SET locked_until = now() - interval '1 second' WHERE id=:a"), {"a": admin_id})
    with platform.begin() as c:
        c.execute(text("SELECT platform_session_issue(:h, :a, :s)"), {"h": digest("t2"), "a": admin_id, "s": step(-1)})
    with admin.connect() as c:
        assert c.scalar(text("SELECT failed_logins FROM platform_admins WHERE id=:a"), {"a": admin_id}) == 0
    # A session never lasts more than one hour (CHECK), and an expired one is refused.
    with pytest.raises(DBAPIError, match="check"), admin.begin() as c:
        c.execute(text("""INSERT INTO platform_sessions(id, admin_id, token_hash, created_at, expires_at)
          VALUES (gen_random_uuid(), :a, :h, now(), now() + interval '2 hours')"""), {"a": admin_id, "h": digest("t3")})
    with admin.begin() as c:
        c.execute(text("UPDATE platform_sessions SET expires_at = created_at WHERE token_hash=:h"), {"h": digest("t2")})
    with platform.begin() as c:
        assert c.execute(text("SELECT * FROM platform_session_lookup(:h)"), {"h": digest("t2")}).first() is None
    with platform.begin() as c:
        c.execute(text("SELECT platform_session_issue(:h, :a, :s)"), {"h": digest("t4"), "a": admin_id, "s": step()})
    platform_admin.suspend(admin, email="chu@platform168.invalid")
    with platform.begin() as c:
        assert c.execute(text("SELECT * FROM platform_session_lookup(:h)"), {"h": digest("t4")}).first() is None
        assert c.execute(text("SELECT * FROM platform_login_lookup('chu@platform168.invalid')")).first() is None


def test_nc_168_04_audit_append_only(admin, key):
    admin_id, _ = make_admin(admin, key)
    for sql in ("UPDATE platform_audit_events SET action='platform.x' WHERE admin_id=:a",
                "DELETE FROM platform_audit_events WHERE admin_id=:a"):
        with pytest.raises(DBAPIError, match="append-only"), admin.begin() as c:
            c.execute(text(sql), {"a": admin_id})
    with pytest.raises(DBAPIError, match="append-only"), admin.begin() as c:
        c.execute(text("TRUNCATE platform_audit_events"))


def test_168_05_cli_refusals(admin, key):
    make_admin(admin, key)
    with pytest.raises(platform_admin.AdminError, match="already exists"):
        make_admin(admin, key, email="CHU@platform168.invalid")
    with pytest.raises(platform_admin.AdminError, match="password"):
        platform_admin.add(admin, email="b@platform168.invalid", name="B", password="ngan", key=key)
    with pytest.raises(platform_admin.AdminError, match="email"):
        platform_admin.add(admin, email="khong-hop-le", name="B", password=ADMIN_PASSWORD, key=key)
    app = create_engine(os.environ["DATABASE_URL"])
    try:
        with pytest.raises((platform_admin.AdminError, DBAPIError)):
            platform_admin.add(app, email="c@platform168.invalid", name="C", password=ADMIN_PASSWORD, key=key)
    finally:
        app.dispose()
    with admin.connect() as c:
        stored = c.scalar(text("SELECT totp_ciphertext FROM platform_admins WHERE email='chu@platform168.invalid'"))
        assert ADMIN_PASSWORD.encode() not in bytes(stored)
    assert platform_admin.main(["keygen"]) == 0


def test_168_06_totp_rfc6238_and_sealing(key):
    # RFC 6238 appendix B, SHA-1 secret "12345678901234567890": T=59 -> 94287082 (8 digits), last 6 = 287082.
    secret = b"12345678901234567890"
    assert platform_auth.code_at(secret, 59 // 30) == "287082"
    assert platform_auth.code_at(secret, 1111111109 // 30) == "081804"
    assert platform_auth.verify(secret, "287082", now=59)
    assert platform_auth.verify(secret, "287082", now=59 + 30)  # one step of drift
    assert not platform_auth.verify(secret, "287082", now=59 + 90)
    assert not platform_auth.verify(secret, "28708", now=59) and not platform_auth.verify(secret, "abcdef", now=59)
    a, b = uuid4(), uuid4()
    sealed = platform_auth.seal_secret(key, a, secret)
    assert platform_auth.open_secret(key, a, sealed) == secret
    with pytest.raises(platform_auth.PlatformAuthError):
        platform_auth.open_secret(key, b, sealed)
    with pytest.raises(platform_auth.PlatformAuthError):
        platform_auth.open_secret(base64.b64decode(platform_auth.new_key()), a, sealed)
    with pytest.raises(platform_auth.PlatformAuthError):
        platform_auth.key_from_env({platform_auth.KEY_ENV: "short"})


def test_168_07_every_table_has_a_group(admin):
    """ADR-0008 D9: a new table must be placed in tenant_tables on purpose (backup/reset/purge go by these groups)."""
    with admin.connect() as c:
        tables = set(c.execute(text("""SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
          WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT c.relispartition""")).scalars())
        with_org = set(c.execute(text("""SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
          JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'organization_id' AND NOT a.attisdropped
          WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT c.relispartition""")).scalars())
    listed = set().union(*tenant_tables.GROUPS.values())
    assert sum(len(g) for g in tenant_tables.GROUPS.values()) == len(listed), "a table is in two groups"
    assert tables - listed == set(), f"tables without a group in tenant_tables.py: {sorted(tables - listed)}"
    assert listed - tables == set(), f"tenant_tables.py lists missing tables: {sorted(listed - tables)}"
    # Without organization_id: only platform tables, the organizations row itself and the per-person tables.
    assert tables - with_org <= tenant_tables.PLATFORM | tenant_tables.PERSON_TABLES | {"organizations"}
    assert tenant_tables.PERSON_TABLES | {"organizations"} <= tables - with_org
    assert tenant_tables.PERSON_TABLES <= tenant_tables.IDENTITY
    assert tenant_tables.group_of("cases") == "business" and tenant_tables.group_of("agents") == "config"
    assert tenant_tables.group_of("nope") is None


# Functions that choose organizations for automatic work must skip suspended and deleted ones (ADR-0008 D4).
# Exceptions, on purpose: sign-in lookups keep suspended organizations readable (the API makes them read-only), and
# sync_purge_due must also purge the synced rows of deleted sources.
STATUS_EXEMPT = {"auth_login_lookup", "auth_session_lookup", "sync_purge_due"}


def test_168_08_definer_functions_returning_organizations_filter_status(admin):
    with admin.connect() as c:
        rows = c.execute(text("""SELECT p.proname, p.prosrc FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
          WHERE n.nspname = 'public' AND p.prosecdef AND 'organization_id' = ANY(coalesce(p.proargnames, '{}'))
            AND EXISTS (SELECT 1 FROM unnest(p.proargmodes) m WHERE m IN ('o', 't'))""")).all()
    assert len(rows) >= 13
    missing = [r.proname for r in rows if r.proname not in STATUS_EXEMPT
               and not (re.search(r"o\.status\s*=\s*'active'", r.prosrc, re.IGNORECASE)
                        and re.search(r"o\.deleted_at\s+IS\s+NULL", r.prosrc, re.IGNORECASE))]
    assert missing == [], f"SECURITY DEFINER functions returning organization_id without status/deleted_at filter: {missing}"
