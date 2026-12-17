"""Create the one_auth database role on an existing database (ONE-108, #237).

one_auth is the only role that reads password hashes (auth_login_lookup) and issues sessions (session_issue); the API
uses it in the login route only, through AUTH_DATABASE_URL. New databases get the role from infra/init-roles.sh when
ONE_AUTH_PASSWORD is set. On a database created before ONE-108 the operator runs this once (bootstrap role, see
docs/ONBOARDING.md):
  docker compose run --rm -e BOOTSTRAP_DATABASE_URL -e ONE_AUTH_PASSWORD api python -m provision_auth
Running it again keeps the role and re-applies the grants (grant_one_auth(), migration 090); the password is never
printed.
"""
import os
import sys

from provision_sync import provision_role
from sqlalchemy import create_engine


def provision(admin, password):
    try:
        return provision_role(admin, "one_auth", password, "grant_one_auth", "090_session_functions")
    except ValueError as exc:
        raise ValueError(str(exc).replace("the one_auth password", "ONE_AUTH_PASSWORD")) from None


def main():
    url, password = os.environ.get("BOOTSTRAP_DATABASE_URL"), os.environ.get("ONE_AUTH_PASSWORD")
    if not url or not password:
        print("Set BOOTSTRAP_DATABASE_URL and ONE_AUTH_PASSWORD (see docs/ONBOARDING.md)", file=sys.stderr)
        return 2
    engine = create_engine(url, hide_parameters=True)
    try:
        result = provision(engine, password)
    except ValueError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    finally:
        engine.dispose()
    print(f"Role one_auth {result}; grants applied.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
