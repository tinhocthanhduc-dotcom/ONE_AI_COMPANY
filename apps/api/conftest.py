"""Shared test setup.

ONE-155: the control group (effect.py) keeps ~10% of eligible old customers without a case. Tests written before it
seed random customers and expect every eligible one to get a case, so the default share is 0 in tests; the effect
tests set it themselves.

ONE-219: some test files work out "today" once, when they are loaded, while the code under test asks the clock again.
A run that passed midnight in Vietnam between the two failed without a bug. Those files now run first, and a run that
starts around midnight waits for the new day before any file is loaded. Nothing is skipped.
"""
import os
import sys
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

VN = ZoneInfo("Asia/Ho_Chi_Minh")
BEFORE_MIDNIGHT = timedelta(minutes=10)  # longer than the files below take together
AFTER_MIDNIGHT = timedelta(minutes=7)  # their data is dated up to 5 minutes ago and must fall on the same day


def midnight_wait(now):
    """How long to wait so that the files with a fixed day do not see midnight in Vietnam."""
    today = datetime.combine(now.date(), datetime.min.time(), tzinfo=VN)
    if now < today + AFTER_MIDNIGHT:
        return today + AFTER_MIDNIGHT - now
    tomorrow = today + timedelta(days=1)
    return tomorrow + AFTER_MIDNIGHT - now if now >= tomorrow - BEFORE_MIDNIGHT else timedelta(0)


def keeps_day(module):
    """True when a constant of the module holds the current day."""
    days = {datetime.now(VN).date(), (datetime.now(VN) - timedelta(days=1)).date()}
    months = {day.isoformat()[:7] for day in days}

    def current(value):
        if isinstance(value, dict):
            return any(map(current, value.values()))
        if isinstance(value, datetime):
            return value.astimezone(VN).date() in days
        return value in days if isinstance(value, date) else isinstance(value, str) and value[:7] in months

    return any(name.isupper() and current(value) for name, value in vars(module).items())


def fixes_day(item, known={}):  # noqa: B006 - one answer per module for the whole run
    """True for a test in a file that keeps the current day in a constant, or uses helpers of such a file."""
    module = item.module
    if module not in known:
        used = {getattr(value, "__module__", None) for value in vars(module).values() if callable(value)}
        used = {sys.modules[name] for name in used if isinstance(name, str) and name.startswith("test_")}
        known[module] = any(map(keeps_day, {module, *used}))
    return known[module]


def pytest_configure(config):
    wait = midnight_wait(datetime.now(VN)).total_seconds()
    if wait and os.environ.get("TEST_ADMIN_DATABASE_URL") and not config.option.collectonly:
        print(f"ONE-219: around midnight in Vietnam, waiting {wait:.0f}s for the new day", file=sys.stderr, flush=True)
        time.sleep(wait)


def pytest_collection_modifyitems(items):
    items.sort(key=lambda item: not fixes_day(item))  # stable: the order is otherwise unchanged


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
