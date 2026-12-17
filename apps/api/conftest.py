"""Shared test setup.

ONE-155: the control group (effect.py) keeps ~10% of eligible old customers without a case. Tests written before it
seed random customers and expect every eligible one to get a case, so the default share is 0 in tests; the effect
tests set it themselves.
"""
import pytest


@pytest.fixture(autouse=True)
def _no_control_group(monkeypatch):
    import effect
    monkeypatch.setattr(effect, "DEFAULT_PCT", 0)


AUTH_TEST_PASSWORD = "local_auth_only"


@pytest.fixture(autouse=True, scope="session")
def _auth_role():
    """ONE-108: the login route uses its own role (one_auth). CI and local test databases are made by
    infra/init-roles.sh without ONE_AUTH_PASSWORD, so create the role here (as the deployment's provision_auth does)
    and point AUTH_DATABASE_URL at it, unless the environment already set one."""
    import os

    admin_url = os.environ.get("TEST_ADMIN_DATABASE_URL")
    if not admin_url or not os.environ.get("DATABASE_URL"):
        yield
        return
    import provision_auth
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    admin = create_engine(admin_url)
    try:
        provision_auth.provision(admin, AUTH_TEST_PASSWORD)
    finally:
        admin.dispose()
    if not os.environ.get("AUTH_DATABASE_URL"):
        url = make_url(os.environ["DATABASE_URL"]).set(username="one_auth", password=AUTH_TEST_PASSWORD)
        os.environ["AUTH_DATABASE_URL"] = url.render_as_string(hide_password=False)
    yield
