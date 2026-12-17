"""Create the one_platform database role on an existing database (ONE-168, ADR-0008 D2).

one_platform is the login role of the platform admin service: no table privilege anywhere, EXECUTE on the platform_*
functions only (grant_one_platform(), migration 091). New databases get it from infra/init-roles.sh when
ONE_PLATFORM_PASSWORD is set. On a database created before ONE-168 the operator runs once (bootstrap role):
  docker compose run --rm -e BOOTSTRAP_DATABASE_URL -e ONE_PLATFORM_PASSWORD api python -m provision_platform
"""
import os
import sys

from provision_sync import provision_role
from sqlalchemy import create_engine


def provision(admin, password):
    try:
        return provision_role(admin, "one_platform", password, "grant_one_platform", "091_platform_admin")
    except ValueError as exc:
        raise ValueError(str(exc).replace("the one_platform password", "ONE_PLATFORM_PASSWORD")) from None


def main():
    url, password = os.environ.get("BOOTSTRAP_DATABASE_URL"), os.environ.get("ONE_PLATFORM_PASSWORD")
    if not url or not password:
        print("Set BOOTSTRAP_DATABASE_URL and ONE_PLATFORM_PASSWORD (see docs/ONBOARDING.md)", file=sys.stderr)
        return 2
    engine = create_engine(url, hide_parameters=True)
    try:
        result = provision(engine, password)
    except ValueError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    finally:
        engine.dispose()
    print(f"Role one_platform {result}; grants applied.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
