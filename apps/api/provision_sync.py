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


def provision_role(admin, role, password, grant_function, migration):
    """Create or update a LOGIN role (no superuser, no RLS bypass) and apply its grants from grant_function()."""
    if not isinstance(password, str) or len(password) < 12:
        raise ValueError(f"the {role} password must be at least 12 characters")
    with admin.begin() as c:
        if not c.scalar(text("SELECT rolsuper FROM pg_roles WHERE rolname=current_user")):
            raise ValueError("BOOTSTRAP_DATABASE_URL must use the bootstrap (superuser) role")
        if not c.scalar(text("SELECT to_regprocedure(:fn) IS NOT NULL"), {"fn": f"{grant_function}()"}):
            raise ValueError(f"run the migrations first ({migration})")
        exists = c.scalar(text("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname=:r)"), {"r": role})
        # Password as a bound literal through format(): never interpolated into SQL by Python.
        verb = "ALTER" if exists else "CREATE"
        statement = c.scalar(text(f"""SELECT format('{verb} ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOBYPASSRLS
          NOCREATEDB NOCREATEROLE NOINHERIT', CAST(:role AS text), CAST(:pw AS text))"""), {"role": role, "pw": password})
        c.execute(text(statement))
        c.execute(text(f"SELECT {grant_function}()"))
    return "updated" if exists else "created"


def provision(admin, password):
    try:
        return provision_role(admin, "one_sync", password, "grant_one_sync", "019_sync_role")
    except ValueError as exc:
        raise ValueError(str(exc).replace("the one_sync password", "ONE_SYNC_PASSWORD")) from None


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
