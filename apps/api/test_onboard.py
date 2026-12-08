"""ONE-031 standard customer onboarding: one transaction, identity via bootstrap, the rest under RLS."""
import os
from datetime import datetime
from uuid import uuid4

import audit
import onboard
import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from main import _buckets, app, engine
from sqlalchemy import create_engine, text

PASSWORD = "synthetic-password-031"
VN_NOW = datetime(2026, 12, 8, 9, 0, tzinfo=onboard.VN)


@pytest.fixture
def admin():
    eng = create_engine(os.environ["TEST_ADMIN_DATABASE_URL"])
    marker = uuid4().hex[:8]
    yield eng, marker
    with eng.begin() as c:
        orgs = c.execute(text("SELECT id FROM organizations WHERE slug LIKE :m"), {"m": f"%{marker}%"}).scalars().all()
        users = c.execute(text("SELECT id FROM users WHERE email LIKE :m"), {"m": f"%{marker}%"}).scalars().all()
        for org in orgs:
            for table in ("budget_accounts", "business_profiles", "policy_versions", "agents", "audit_events", "memberships"):
                c.execute(text(f"DELETE FROM {table} WHERE organization_id=:o"), {"o": org})
        for user in users:
            c.execute(text("DELETE FROM sessions WHERE user_id=:u"), {"u": user})
            c.execute(text("DELETE FROM memberships WHERE user_id=:u"), {"u": user})
            c.execute(text("DELETE FROM user_credentials WHERE user_id=:u"), {"u": user})
            c.execute(text("DELETE FROM users WHERE id=:u"), {"u": user})
        for org in orgs:
            c.execute(text("DELETE FROM organizations WHERE id=:o"), {"o": org})
    eng.dispose()


def req(marker, **kw):
    base = {"org_name": f"Công ty Thử {marker}", "owner_email": f"Chu.{marker}@Example.invalid",
            "password": PASSWORD, "slug": f"thu-{marker}", "owner_name": "Chủ Thử"}
    base.update(kw)
    return onboard.Request(**base)


def counts(eng, marker):
    with eng.connect() as c:
        return (c.scalar(text("SELECT count(*) FROM organizations WHERE slug LIKE :m"), {"m": f"%{marker}%"}),
                c.scalar(text("SELECT count(*) FROM users WHERE email LIKE :m"), {"m": f"%{marker}%"}))


def test_nc_031_01_full_setup_and_owner_can_sign_in(admin):
    eng, marker = admin
    s = onboard.onboard(eng, req(marker, monthly_vnd=50_000), now=VN_NOW)
    assert PASSWORD not in repr(s) and s["owner_email"] == f"chu.{marker}@example.invalid"
    assert s["slug"] == f"thu-{marker}" and set(s["agents"]) == set(onboard.ROLES)
    org = s["organization_id"]
    with eng.connect() as c:
        assert c.execute(text("SELECT name,status FROM organizations WHERE id=:o"), {"o": org}).one() == (f"Công ty Thử {marker}", "active")
        assert c.scalar(text("SELECT role FROM memberships WHERE organization_id=:o AND user_id=:u AND status='active'"),
                        {"o": org, "u": s["owner_user_id"]}) == "owner"
        hashed = c.scalar(text("SELECT password_hash FROM user_credentials WHERE user_id=:u"), {"u": s["owner_user_id"]})
        assert hashed.startswith("$argon2id$") and PasswordHasher().verify(hashed, PASSWORD)
        policy = c.execute(text("SELECT version, document FROM policy_versions WHERE organization_id=:o"), {"o": org}).all()
        assert [(p.version, p.document["created_via"]) for p in policy] == [(1, "onboard")]
        profile = c.execute(text("SELECT version, document FROM business_profiles WHERE organization_id=:o"), {"o": org}).all()
        assert [(p.version, p.document["name"], p.document["currency"]) for p in profile] == [(1, f"Công ty Thử {marker}", "VND")]
        agents = c.execute(text("SELECT role_key, model_key, status FROM agents WHERE organization_id=:o"), {"o": org}).all()
        assert sorted(agents) == sorted((r, "fake", "active") for r in onboard.ROLES)
        budgets = c.execute(text("SELECT scope, period, period_start, limit_minor FROM budget_accounts WHERE organization_id=:o"), {"o": org}).all()
        assert len(budgets) == 1 + len(onboard.ROLES)
        assert {(b.period, str(b.period_start), b.limit_minor) for b in budgets} == {("month", "2026-12-01", 50_000)}
        events = c.execute(text("SELECT action, actor_type, metadata::text AS m FROM audit_events WHERE organization_id=:o"), {"o": org}).all()
        assert [(e.action, e.actor_type) for e in events] == [("org.onboard", "system")]
        assert marker not in events[0].m and PASSWORD not in events[0].m  # no email, name or secret
    _buckets.clear()
    with TestClient(app, base_url="https://testserver") as client:
        login = client.post("/auth/login", json={"email": f"CHU.{marker}@example.invalid", "password": PASSWORD})
        assert login.status_code == 200
        listed = client.get("/org/agents")
        assert listed.status_code == 200
        assert sorted(a["role_key"] for a in listed.json()) == sorted(onboard.ROLES)
        assert client.get("/org/policy-versions/current").json()["version"] == 1


def test_nc_031_02_existing_email_refused_case_insensitive(admin):
    eng, marker = admin
    onboard.onboard(eng, req(marker), now=VN_NOW)
    before = counts(eng, marker)
    with pytest.raises(onboard.OnboardError, match="owner-email"):
        onboard.onboard(eng, req(marker, slug=f"khac-{marker}", owner_email=f"CHU.{marker}@example.INVALID"), now=VN_NOW)
    assert counts(eng, marker) == before


def test_nc_031_03_existing_slug_refused(admin):
    eng, marker = admin
    onboard.onboard(eng, req(marker), now=VN_NOW)
    before = counts(eng, marker)
    with pytest.raises(onboard.OnboardError, match="slug"):
        onboard.onboard(eng, req(marker, owner_email=f"khac.{marker}@example.invalid"), now=VN_NOW)
    assert counts(eng, marker) == before


@pytest.mark.parametrize("bad", [
    {"org_name": "   "}, {"org_name": "x" * 201}, {"owner_email": "khong-phai-email"}, {"owner_email": "a b@x.vn"},
    {"slug": "-abc"}, {"slug": "AB"}, {"slug": "co dau"}, {"slug": "a" * 41},
    {"password": "short"}, {"password": "x" * 1025},
    {"monthly_vnd": -1}, {"monthly_vnd": onboard.MAX_BUDGET_MINOR + 1}, {"monthly_vnd": 1.5}, {"monthly_vnd": True},
    {"owner_name": "x" * 201},
])
def test_nc_031_04_bad_input_refused_before_any_write(admin, bad):
    eng, marker = admin
    with pytest.raises(onboard.OnboardError) as err:
        onboard.onboard(eng, req(marker, **bad), now=VN_NOW)
    assert PASSWORD not in str(err.value)
    assert counts(eng, marker) == (0, 0)


def test_nc_031_05_failure_after_identity_rows_rolls_everything_back(admin, monkeypatch):
    eng, marker = admin

    def boom(*a, **kw):
        raise RuntimeError("audit down")
    monkeypatch.setattr(audit, "record", boom)
    with pytest.raises(RuntimeError):
        onboard.onboard(eng, req(marker), now=VN_NOW)
    assert counts(eng, marker) == (0, 0)


def test_nc_031_06_tenant_rows_written_as_one_app_under_rls(admin, monkeypatch):
    """Another organization's rows are invisible while the policy, agents and budgets are written."""
    eng, marker = admin
    other = onboard.onboard(eng, req(marker, slug=f"khac-{marker}", owner_email=f"khac.{marker}@example.invalid"), now=VN_NOW)
    seen = {}
    real = audit.record

    def spy(c, org, action, **kw):
        seen["user"] = c.scalar(text("SELECT current_user"))
        seen["orgs"] = c.execute(text("SELECT DISTINCT organization_id FROM agents")).scalars().all()
        seen["budgets"] = c.scalar(text("SELECT count(*) FROM budget_accounts"))
        return real(c, org, action, **kw)
    monkeypatch.setattr(audit, "record", spy)
    s = onboard.onboard(eng, req(marker), now=VN_NOW)
    assert seen["user"] == "one_app"
    assert [str(o) for o in seen["orgs"]] == [s["organization_id"]] != [other["organization_id"]]
    assert seen["budgets"] == 1 + len(onboard.ROLES)


def test_nc_031_07_role_without_rls_bypass_refused(admin):
    _, marker = admin
    with pytest.raises(onboard.OnboardError, match="bootstrap role"):
        onboard.onboard(engine(), req(marker), now=VN_NOW)


def test_nc_031_08_cli_password_hidden_twice_and_never_an_argument(admin, monkeypatch, capsys):
    eng, marker = admin
    monkeypatch.setenv("BOOTSTRAP_DATABASE_URL", os.environ["TEST_ADMIN_DATABASE_URL"])
    args = ["--org-name", f"CLI {marker}", "--owner-email", f"cli.{marker}@example.invalid", "--slug", f"cli-{marker}"]
    with pytest.raises(SystemExit):
        onboard.main(args + ["--password", PASSWORD], ask=lambda _p: PASSWORD)
    answers = iter([PASSWORD, PASSWORD + "x"])
    assert onboard.main(args, ask=lambda _p: next(answers)) == 2
    assert "do not match" in capsys.readouterr().err and counts(eng, marker) == (0, 0)
    asked = []
    assert onboard.main(args[:-2] + ["--slug=-bad-"], ask=lambda p: asked.append(p) or PASSWORD) == 2
    assert asked == [] and counts(eng, marker) == (0, 0)  # bad input refused before the password prompt
    assert onboard.main(args, ask=lambda _p: PASSWORD) == 0
    out = capsys.readouterr().out
    assert f"cli-{marker}" in out and "Ngan sach = 0" in out and PASSWORD not in out
    assert counts(eng, marker) == (1, 1)


def test_slugify_any_name():
    assert onboard.slugify("Công ty TNHH Đức Việt") == "cong-ty-tnhh-duc-viet"
    assert onboard.slugify("ABC & Co.") == "abc-co"
    assert onboard.slugify("!!!").startswith("org-")
    assert onboard.SLUG_RE.match(onboard.slugify("x" * 80))
