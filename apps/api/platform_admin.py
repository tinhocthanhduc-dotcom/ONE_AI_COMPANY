"""Platform administrators of ONE (ONE-168, ADR-0008 D1), from the server's command line with the bootstrap role.

  python -m platform_admin keygen
      prints a new ONE_PLATFORM_TOTP_KEY for .env (once per server).
  python -m platform_admin add --email you@example.com --name "Ten"
      asks the password twice (hidden), creates the admin and prints the TOTP setup link ONCE: scan it with Google
      Authenticator or Authy. Needs BOOTSTRAP_DATABASE_URL and ONE_PLATFORM_TOTP_KEY in the environment.
  python -m platform_admin suspend --email you@example.com
      blocks the admin and ends every session.

These accounts are not accounts of any organization: they cannot sign in to the tenant web, and no owner can become
one from the web.
"""
import argparse
import getpass
import json
import os
import re
import sys
from uuid import uuid4

import platform_auth
from argon2 import PasswordHasher
from sqlalchemy import create_engine, text

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[a-z0-9-]+(?:\.[a-z0-9-]+)+$")
MIN_PASSWORD, MAX_PASSWORD = 14, 1024


class AdminError(ValueError):
    """Input refused or precondition failed; nothing was written."""


def _bootstrap(conn):
    if not conn.scalar(text("SELECT rolsuper FROM pg_roles WHERE rolname=current_user")):
        raise AdminError("BOOTSTRAP_DATABASE_URL must use the bootstrap (superuser) role")


def add(admin_engine, *, email, name, password, key):
    email = (email or "").strip().lower()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise AdminError("email: not a valid email address")
    name = " ".join((name or "").split())
    if not 1 <= len(name) <= 200:
        raise AdminError("name: 1 to 200 characters")
    if not isinstance(password, str) or not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise AdminError(f"password: {MIN_PASSWORD} to {MAX_PASSWORD} characters")
    admin_id, secret = uuid4(), platform_auth.new_secret()
    sealed = platform_auth.seal_secret(key, admin_id, secret)
    with admin_engine.begin() as c:
        _bootstrap(c)
        if c.scalar(text("SELECT 1 FROM platform_admins WHERE email=:e"), {"e": email}):
            raise AdminError("email: a platform admin with this email already exists")
        c.execute(text("""INSERT INTO platform_admins(id, email, display_name, password_hash, totp_ciphertext)
          VALUES (:id, :e, :n, :h, :t)"""), {"id": admin_id, "e": email, "n": name,
                                              "h": PasswordHasher().hash(password), "t": sealed})
        c.execute(text("""INSERT INTO platform_audit_events(admin_id, action, metadata)
          VALUES (:id, 'platform.admin_add', CAST(:m AS jsonb))"""), {"id": admin_id, "m": json.dumps({"via": "cli"})})
    return admin_id, platform_auth.otpauth_uri(secret, email)


def suspend(admin_engine, *, email):
    email = (email or "").strip().lower()
    with admin_engine.begin() as c:
        _bootstrap(c)
        admin_id = c.scalar(text("UPDATE platform_admins SET status='suspended', updated_at=now() WHERE email=:e RETURNING id"),
                            {"e": email})
        if admin_id is None:
            raise AdminError("email: no platform admin with this email")
        c.execute(text("UPDATE platform_sessions SET revoked_at=now() WHERE admin_id=:id AND revoked_at IS NULL"),
                  {"id": admin_id})
        c.execute(text("""INSERT INTO platform_audit_events(admin_id, action, metadata)
          VALUES (:id, 'platform.admin_suspend', '{"via": "cli"}'::jsonb)"""), {"id": admin_id})
    return admin_id


def reset_totp(admin_engine, *, email, key):
    """ONE-174: a new TOTP secret for an admin who lost the authenticator; every session ends, the old code stops."""
    email = (email or "").strip().lower()
    secret = platform_auth.new_secret()
    with admin_engine.begin() as c:
        _bootstrap(c)
        admin_id = c.scalar(text("SELECT id FROM platform_admins WHERE email=:e FOR UPDATE"), {"e": email})
        if admin_id is None:
            raise AdminError("email: no platform admin with this email")
        c.execute(text("""UPDATE platform_admins SET totp_ciphertext=:t, totp_last_step=NULL, failed_logins=0,
          locked_until=NULL, updated_at=now() WHERE id=:id"""), {"id": admin_id, "t": platform_auth.seal_secret(key, admin_id, secret)})
        c.execute(text("UPDATE platform_sessions SET revoked_at=now() WHERE admin_id=:id AND revoked_at IS NULL"),
                  {"id": admin_id})
        c.execute(text("""INSERT INTO platform_audit_events(admin_id, action, metadata)
          VALUES (:id, 'platform.admin_reset_totp', '{"via": "cli"}'::jsonb)"""), {"id": admin_id})
    return admin_id, platform_auth.otpauth_uri(secret, email)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="platform_admin")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("keygen")
    p_add = sub.add_parser("add")
    p_add.add_argument("--email", required=True)
    p_add.add_argument("--name", required=True)
    p_sus = sub.add_parser("suspend")
    p_sus.add_argument("--email", required=True)
    p_totp = sub.add_parser("reset-totp")
    p_totp.add_argument("--email", required=True)
    args = parser.parse_args(argv)
    if args.command == "keygen":
        print(f"{platform_auth.KEY_ENV}={platform_auth.new_key()}")
        return 0
    url = os.environ.get("BOOTSTRAP_DATABASE_URL")
    if not url:
        print("export BOOTSTRAP_DATABASE_URL first (see docs/ONBOARDING.md)", file=sys.stderr)
        return 2
    engine = create_engine(url, hide_parameters=True)
    try:
        if args.command == "add":
            key = platform_auth.key_from_env()
            password = getpass.getpass("Mat khau quan tri (>= 14 ky tu): ")
            if password != getpass.getpass("Nhap lai: "):
                raise AdminError("password: the two entries differ")
            _, uri = add(engine, email=args.email, name=args.name, password=password, key=key)
            print("Da tao. Quet link nay bang Google Authenticator/Authy (chi hien MOT lan, khong luu lai):")
            print(uri)
        elif args.command == "reset-totp":
            _, uri = reset_totp(engine, email=args.email, key=platform_auth.key_from_env())
            print("Da cap ma moi, ma cu het hieu luc, moi phien da dang xuat. Them link nay vao Google Authenticator"
                  " (chi hien MOT lan):")
            print(uri)
        else:
            suspend(engine, email=args.email)
            print("Da khoa quan tri vien va dang xuat moi phien.")
    except (AdminError, platform_auth.PlatformAuthError) as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
