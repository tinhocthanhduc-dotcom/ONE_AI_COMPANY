"""ONE-232 (DATA-CONTRACT §156): a plan stops adding, never what already runs; no plan stops nothing."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, BrokenBarrierError
from uuid import uuid4

import onboard
import plans
import pytest
import system_health
from budget import available, reconcile, reserve
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_admin169 import admin, csrf, setup  # noqa: F401  (fixtures)
from test_admin173 import create, ctx, org_id, signed_in  # noqa: F401  (fixture)
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_budget import budget_context  # noqa: F401  (fixture)
from test_ledger import as_role

FILE = {"kind": "xlsx_upload", "entity": "products", "name": "F", "mapping": {"external_id": "Mã", "name": "Tên"}}
SHEET = {"kind": "google_sheets", "entity": "products", "name": "S", "source_ref": "a" * 30, "config": {"sheet": "S"},
         "mapping": {"external_id": "Mã", "name": "Tên"}}


@pytest.fixture
def pctx(budget_context):  # noqa: F811
    budget_context["client"] = sign_in(budget_context)
    yield budget_context
    with budget_context["admin"].begin() as c:
        for table in ("plan_limits", "source_files", "sync_runs", "data_sources"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), budget_context)


def put(ctx, code, runs=0, sources=0):  # noqa: F811
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO plan_limits(organization_id, plan_code, extra_runs, extra_sources) VALUES (:a, :p, :r, :s)
          ON CONFLICT (organization_id) DO UPDATE SET plan_code = :p, extra_runs = :r, extra_sources = :s"""),
                  {"a": ctx["a"], "p": code, "r": runs, "s": sources})


def tenant(ctx):  # noqa: F811
    return tenant_transaction(engine(), TenantContext(ctx["a"]))


def new_run(ctx):  # noqa: F811
    run, task = uuid4(), uuid4()
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO tasks(id,organization_id,title,input,state,assignee_type,agent_id,created_by,idempotency_key,
          request_hash) VALUES (:id,:a,'x','{}','ready','agent',:agent,:owner,:key,:hash)"""),
                  {**ctx, "id": task, "key": str(task), "hash": "0" * 64})
        c.execute(text("UPDATE tasks SET state = 'running' WHERE id = :id"), {"id": task})
        c.execute(text("""INSERT INTO task_runs(id,organization_id,task_id,attempt,worker_id,status,agent_id)
          VALUES (:id,:a,:task2,1,:owner,'running',:agent)"""), {**ctx, "id": run, "task2": task})
    return run


def call(ctx, run):  # noqa: F811
    with tenant(ctx) as c:
        return reserve(c, ctx["a"], ctx["agent"], uuid4(), 10, run, "fake", "fake")


def test_nc_232_01_no_plan_limits_nothing_and_one_app_cannot_write_it(pctx):
    assert pctx["client"].get("/org/plan").json() == {"plan": None}
    assert pctx["client"].get("/me").json()["not_in_plan"] == []
    for _ in range(3):
        assert pctx["client"].post("/org/agents", json={"role_key": "sales"}).status_code == 201
    with pytest.raises(DBAPIError, match="permission denied"), tenant(pctx) as c:
        c.execute(text("INSERT INTO plan_limits(organization_id, plan_code) VALUES (:a, 'DOANHNGHIEP')"), pctx)


def test_nc_232_02_agents_and_sources_stop_at_the_plan(pctx):
    put(pctx, "KHOIDAU")  # 4 agents, the fixture has 2; 1 source
    owner = pctx["client"]
    made = [owner.post("/org/agents", json={"role_key": "sales"}) for _ in range(3)]
    assert [r.status_code for r in made] == [201, 201, 402] and made[2].json()["detail"] == "Plan limit: agents"
    with pctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM agents WHERE organization_id = :a"), pctx) == 4  # the fifth left nothing
    first = made[0].json()["id"]
    assert owner.post(f"/org/agents/{first}/status", json={"status": "suspended"}).status_code == 200
    assert owner.post("/org/agents", json={"role_key": "sales"}).status_code == 201
    assert owner.post(f"/org/agents/{first}/status", json={"status": "active"}).status_code == 402
    assert owner.post("/org/data-sources", json=FILE).status_code == 201
    assert owner.post("/org/data-sources", json={**FILE, "name": "F2"}).status_code == 201  # files are one source together
    assert owner.post("/org/data-sources", json=SHEET).status_code == 402
    put(pctx, "KHOIDAU", sources=1)
    assert owner.post("/org/data-sources", json=SHEET).status_code == 201
    used = {x["what"]: (x["used"], x["limit"]) for x in owner.get("/org/plan").json()["plan"]["limits"]}
    assert used["agents"] == (4, 4) and used["sources"] == (2, 2)
    assert "/ads" in owner.get("/me").json()["not_in_plan"]


def test_nc_232_03_people_stop_at_the_plan(pctx, monkeypatch):
    with pctx["admin"].connect() as c:
        people = c.scalar(text("""SELECT count(*) FROM memberships WHERE organization_id = :a AND status = 'active'
          AND deleted_at IS NULL"""), pctx)
    monkeypatch.setitem(plans.PLANS, "KHOIDAU", {**plans.PLANS["KHOIDAU"], "users": people + 1})
    put(pctx, "KHOIDAU")
    person = {"name": "Thử", "role": "operator", "department": None, "password": "synthetic-password-123"}
    emails = [f"{uuid4().hex}@plan232.invalid" for _ in range(2)]
    try:
        first = pctx["client"].post("/org/staff/accounts", json={**person, "email": emails[0]})
        assert first.status_code == 201, first.text
        assert pctx["client"].post("/org/staff/accounts", json={**person, "email": emails[1]}).status_code == 402
        with pctx["admin"].connect() as c:
            assert not c.scalar(text("SELECT count(*) FROM users WHERE email = :e"), {"e": emails[1]})
    finally:
        with pctx["admin"].begin() as c:
            ids = c.execute(text("SELECT id FROM users WHERE email = ANY(:e)"), {"e": emails}).scalars().all()
            for table in ("memberships", "user_credentials"):
                c.execute(text(f"DELETE FROM {table} WHERE user_id = ANY(:i)"), {"i": ids})
            c.execute(text("DELETE FROM users WHERE id = ANY(:i)"), {"i": ids})


def test_nc_232_04_runs_are_counted_once_and_a_started_run_goes_on(pctx, monkeypatch):
    monkeypatch.setitem(plans.PLANS, "KHOIDAU", {**plans.PLANS["KHOIDAU"], "runs": 1})
    put(pctx, "KHOIDAU")
    other = new_run(pctx)
    assert call(pctx, pctx["run"]) and call(pctx, pctx["run"])  # two calls of one run
    assert not call(pctx, other)
    with tenant(pctx) as c:
        assert plans.used(c, "runs") == 1
        assert any(p["key"] == "plan_runs" for p in system_health.status(c)["problems"])
    put(pctx, "KHOIDAU", runs=1)
    assert call(pctx, other)


def test_nc_232_07_no_runs_left_is_a_budget_used_up(pctx, monkeypatch):
    monkeypatch.setitem(plans.PLANS, "KHOIDAU", {**plans.PLANS["KHOIDAU"], "runs": 1})
    put(pctx, "KHOIDAU")

    def room():  # what the scheduler and "AI làm Việc" ask before they make a task
        with tenant(pctx) as c:
            return available(c, pctx["a"], pctx["agent"])
    assert room()
    held = uuid4()
    with tenant(pctx) as c:
        assert reserve(c, pctx["a"], pctx["agent"], held, 10, pctx["run"], "fake", "fake")
    assert not room()
    with pctx["admin"].begin() as c:  # a run of last month does not count
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE usage_ledger SET created_at = now() - interval '32 days' WHERE organization_id = :a"), pctx)
    assert room()
    with pctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE usage_ledger SET created_at = now() WHERE organization_id = :a"), pctx)
    assert not room()
    with tenant(pctx) as c:  # nothing was used and the money is given back
        assert reconcile(c, pctx["a"], held, 0)
    assert room()


def test_nc_232_08_two_agents_at_once_and_people_let_back_in(pctx, monkeypatch):
    owner = pctx["client"]
    ids = [owner.post("/org/agents", json={"role_key": "sales"}).json()["id"] for _ in range(2)]
    for i in ids:
        owner.post(f"/org/agents/{i}/status", json={"status": "suspended"})
    monkeypatch.setitem(plans.PLANS, "KHOIDAU", {**plans.PLANS["KHOIDAU"], "agents": 3})  # the fixture has 2
    put(pctx, "KHOIDAU")
    inside = Barrier(2, timeout=10)
    real = plans.current

    def current(conn):  # both have switched their agent on and neither has committed
        plan = real(conn)
        try:
            inside.wait()
        except BrokenBarrierError:
            pass
        return plan
    monkeypatch.setattr(plans, "current", current)
    others = [sign_in(pctx) for _ in ids]
    with ThreadPoolExecutor(2) as pool:
        got = list(pool.map(lambda x: x[0].post(f"/org/agents/{x[1]}/status", json={"status": "active"}).status_code,
                            zip(others, ids, strict=True)))
    assert sorted(got) == [200, 402]
    monkeypatch.setattr(plans, "current", real)
    member = pctx["member_viewer"]
    with pctx["admin"].connect() as c:
        user, people = c.execute(text("""SELECT (SELECT user_id FROM memberships WHERE id = :m), count(*) FROM memberships
          WHERE organization_id = :a AND status = 'active' AND deleted_at IS NULL"""), {**pctx, "m": member}).one()
    monkeypatch.setitem(plans.PLANS, "KHOIDAU", {**plans.PLANS["KHOIDAU"], "users": people - 1})
    assert owner.patch(f"/org/memberships/{member}", json={"role": "operator"}).status_code == 200  # already in: not an addition
    for call_, path in ((owner.patch, f"/org/memberships/{member}"), (owner.post, f"/org/staff/{user}/status")):
        assert call_(path, json={"status": "suspended"}).status_code == 200
        assert call_(path, json={"status": "active"}).status_code == 402
        assert owner.patch(f"/org/memberships/{member}", json={"status": "suspended"}).status_code == 200
        put(pctx, "DOANHNGHIEP")
        assert call_(path, json={"status": "active"}).status_code == 200
        put(pctx, "KHOIDAU")


def test_nc_232_09_who_sees_the_plan(pctx):
    for role, status in (("admin", 200), ("operator", 403), ("viewer", 403)):
        assert as_role(pctx, role).get("/org/plan").status_code == status, role


def test_nc_232_05_the_platform_admin_sets_the_plan(ctx):  # noqa: F811
    c = signed_in(ctx)
    r = create(c, slug="admin173-plan", plan="KHOIDAU", monthly_vnd="")
    assert r.status_code == 200, r.text
    org = org_id(ctx["engine"], "admin173-plan")
    with ctx["engine"].connect() as conn:
        roles = conn.execute(text("SELECT role_key FROM agents WHERE organization_id = :o"), {"o": org}).scalars().all()
        limit = conn.scalar(text("SELECT limit_minor FROM budget_accounts WHERE organization_id = :o AND scope = 'org'"), {"o": org})
        assert set(roles) == set(plans.ROLES["KHOIDAU"]) and limit == 50_000

    def save(**f):
        token = csrf(c.get(f"/org/{org}"))
        return c.post(f"/org/{org}/plan", data={"csrf": token, "plan": "TANGTRUONG", "extra_runs": "100", "extra_sources": "", **f})

    def row():
        with ctx["engine"].connect() as conn:
            return conn.execute(text("SELECT plan_code, extra_runs, extra_sources FROM plan_limits WHERE organization_id = :o"),
                                {"o": org}).first()
    assert save().status_code == 200 and tuple(row()) == ("TANGTRUONG", 100, 0)
    for bad in ({"plan": "VIP"}, {"extra_runs": "-1"}, {"extra_runs": "nhiều"}, {"csrf": "x"}):
        assert save(**bad).status_code in (400, 403, 409) and tuple(row()) == ("TANGTRUONG", 100, 0)
    assert save(plan="").status_code == 200 and row() is None


def test_nc_232_06_plans_match_the_price_list():
    from pathlib import Path
    doc = (Path(__file__).resolve().parents[2] / "docs/PRICING.md").read_text(encoding="utf-8")
    cells = {line.split("|")[1].strip(): [x.strip() for x in line.split("|")[2:5]] for line in doc.splitlines() if line.startswith("| ")}
    p = list(plans.PLANS.values())
    assert cells["Mã gói trong Sổ cái ONE"] == [f"`{c}`" for c in plans.PLANS]
    assert [int(x) for x in cells["Người dùng"]] == [x["users"] for x in p]
    assert [int(x.split()[0].replace(".", "")) for x in cells["Lượt chạy agent/tháng"]] == [x["runs"] for x in p]
    assert [int(x.split()[0].replace(".", "")) for x in cells["Ngân sách model tháng đặt cho tổ chức khách"]] == [x["monthly_vnd"] for x in p]
    assert [x.startswith(str(n["agents"])) or f"đủ {n['agents']}" in x.lower() for x, n in zip(cells["Agent"], p, strict=True)] == [True] * 3
    for code, roles in plans.ROLES.items():
        assert len(roles) == plans.PLANS[code]["agents"] and set(roles) <= set(onboard.ROLES)
