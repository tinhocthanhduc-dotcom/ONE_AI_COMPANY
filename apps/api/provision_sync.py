"""Create the one_sync database role on an existing database (ONE-034 PR2).

New databases get the role from infra/init-roles.sh. On a database created before ONE-034, the
operator runs this once (bootstrap role, see docs/ONBOARDING.md):
  docker compose run --rm -e BOOTSTRAP_DATABASE_URL -e ONE_SYNC_PASSWORD api python -m provision_sync
one_sync: LOGIN, no superuser, no RLS bypass; privileges come from grant_one_sync() (migration 019).
Running it again keeps the role and re-applies the grants; the password is never printed.
"""
import os
import sys

from sqlalchemy import create_engine, text


def provision(admin, password):
    if not isinstance(password, str) or len(password) < 12:
        raise ValueError("ONE_SYNC_PASSWORD must be at least 12 characters")
    with admin.begin() as c:
        if not c.scalar(text("SELECT rolsuper FROM pg_roles WHERE rolname=current_user")):
            raise ValueError("BOOTSTRAP_DATABASE_URL must use the bootstrap (superuser) role")
        if not c.scalar(text("SELECT to_regprocedure('grant_one_sync()') IS NOT NULL")):
            raise ValueError("run the migrations first (019_sync_role)")
        exists = c.scalar(text("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='one_sync')"))
        # Password as a bound literal through format(): never interpolated into SQL by Python.
        verb = "ALTER" if exists else "CREATE"
        statement = c.scalar(text(f"""SELECT format('{verb} ROLE one_sync LOGIN PASSWORD %L NOSUPERUSER NOBYPASSRLS
          NOCREATEDB NOCREATEROLE NOINHERIT', CAST(:pw AS text))"""), {"pw": password})
        c.execute(text(statement))
        c.execute(text("SELECT grant_one_sync()"))
    return "updated" if exists else "created"


def main():
    url, password = os.environ.get("BOOTSTRAP_DATABASE_URL"), os.environ.get("ONE_SYNC_PASSWORD")
    if not url or not password:
        print("Set BOOTSTRAP_DATABASE_URL and ONE_SYNC_PASSWORD (see docs/ONBOARDING.md)", file=sys.stderr)
        return 2
    engine = create_engine(url, hide_parameters=True)
    try:
        result = provision(engine, password)
    except ValueError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    finally:
        engine.dispose()
    print(f"Role one_sync {result}; grants applied.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
