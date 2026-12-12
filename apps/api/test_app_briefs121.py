"""ONE-121: work ONE hands to a department app (briefs) and the figures the app reports back (synthetic data)."""
# ruff: noqa: F811
import os
import subprocess
from datetime import date, timedelta
from uuid import uuid4

import app_briefs
import kpis
import main
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401

ALL = ["tasks.write", "inquiries.read", "results.write", "briefs.read"]


@pytest.fixture
def ctx(mctx):
    for key in [k for k in main._buckets if k and str(k[0]).startswith("app-")]:
        main._buckets.pop(key, None)
    yield mctx
    with mctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_results", "app_briefs", "app_tasks", "connected_apps", "inquiries", "kpi_targets"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), mctx)
        c.execute(text("""DELETE FROM audit_events WHERE organization_id IN (:a, :b)
          AND (action LIKE 'connected_app.%' OR action LIKE 'app_%')"""), mctx)
        c.execute(text("UPDATE memberships SET role='viewer' WHERE organization_id=:a AND user_id<>:owner"), mctx)


def connect(c, scopes=ALL, name="App marketing"):
    r = sign_in(c).post("/org/apps", json={"name": name, "department": "marketing",
                                           "base_url": "https://marketing.example.invalid", "scopes": scopes})
    assert r.status_code == 201, r.text
    return r.json()


def as_app(c, key):
    c["client"].cookies.clear()  # an app never uses a signed-in session
    return {"Authorization": f"Bearer {key}"}


def this_month():
    return date.today().replace(day=1)


def brief_body(app_id, **values):
    today = date.today()
    return {"app_id": app_id, "title": "Đẩy bán mực HP 12A, gọi 0912345678", "products": "Mực HP 12A",
            "goal_inquiries": 20, "goal_orders": 5, "budget_minor": 500_000, "start_on": today.isoformat(),
            "due_on": (today + timedelta(days=20)).isoformat()} | values


def make_brief(c, app_id, **values):
    r = sign_in(c).post("/org/app-briefs", json=brief_body(app_id, **values))
    assert r.status_code == 201, r.text
    return r.json()


def results(c, key, items, months=None):
    m = this_month().isoformat()[:7]
    return c["client"].post("/ext/v1/results", json={"months": months or [m], "items": items}, headers=as_app(c, key))


def row(n, **values):
    return {"id": f"C-2612-{n}", "kind": "campaign", "title": f"Chiến dịch {n}", "month": this_month().isoformat()[:7],
            "metrics": {"posts": 3, "posts_web": 2, "posts_facebook": 1, "inquiries": 4, "orders": 2,
                        "revenue_minor": 1_500_000}} | values


def test_nc_121_01_owner_changes_scopes_key_stays(ctx):
    made = connect(ctx, scopes=["tasks.write"])
    client = sign_in(ctx)
    r = client.post(f"/org/apps/{made['id']}/scopes", json={"scopes": ["tasks.write", "briefs.read", "briefs.read"]})
    assert r.status_code == 200 and r.json()["scopes"] == ["briefs.read", "tasks.write"]
    assert ctx["client"].get("/ext/v1/briefs", headers=as_app(ctx, made["key"])).status_code == 200
    client = sign_in(ctx)
    assert client.post(f"/org/apps/{made['id']}/scopes", json={"scopes": ["root"]}).status_code == 422
    assert client.post(f"/org/apps/{uuid4()}/scopes", json={"scopes": ["tasks.write"]}).status_code == 404
    client.post(f"/org/apps/{made['id']}/revoke")
    assert client.post(f"/org/apps/{made['id']}/scopes", json={"scopes": ["tasks.write"]}).status_code == 404
    assert sign_in(ctx, "viewer").post(f"/org/apps/{made['id']}/scopes",
                                       json={"scopes": ["tasks.write"]}).status_code == 403


def test_nc_121_02_brief_flow_draft_send_accept_cancel(ctx):
    made = connect(ctx)
    brief = make_brief(ctx, made["id"])
    assert brief["status"] == "draft" and "0912345678" not in brief["title"]
    headers = as_app(ctx, made["key"])
    assert ctx["client"].get("/ext/v1/briefs", headers=headers).json() == {"briefs": []}  # drafts stay in ONE
    assert ctx["client"].post(f"/ext/v1/briefs/{brief['id']}/accept", json={"app_ref": "C-2612-1"},
                              headers=headers).status_code == 404
    assert sign_in(ctx).post(f"/org/app-briefs/{brief['id']}/send").json()["status"] == "sent"
    seen = ctx["client"].get("/ext/v1/briefs", headers=as_app(ctx, made["key"])).json()["briefs"]
    assert [b["id"] for b in seen] == [brief["id"]]
    assert set(seen[0]) == {"id", "kind", "title", "products", "note", "goal_inquiries", "goal_orders", "budget_minor",
                            "start_on", "due_on", "status", "app_ref"}
    accept = f"/ext/v1/briefs/{brief['id']}/accept"
    assert ctx["client"].post(accept, json={"app_ref": "C-2612-1"}, headers=headers).json()["status"] == "accepted"
    assert ctx["client"].post(accept, json={"app_ref": "C-2612-1"}, headers=headers).status_code == 200  # repeat
    assert ctx["client"].post(accept, json={"app_ref": "C-2612-2"}, headers=headers).status_code == 409
    assert ctx["client"].post(accept, json={"app_ref": "bad ref"}, headers=headers).status_code == 422
    client = sign_in(ctx)
    assert client.post(f"/org/app-briefs/{brief['id']}/cancel").json()["status"] == "cancelled"
    assert client.post(f"/org/app-briefs/{brief['id']}/send").status_code == 409
    assert client.post(f"/org/app-briefs/{brief['id']}/cancel").status_code == 409
    assert client.post(f"/org/app-briefs/{uuid4()}/cancel").status_code == 404
    seen = ctx["client"].get("/ext/v1/briefs", headers=as_app(ctx, made["key"])).json()["briefs"]
    assert [(b["id"], b["status"]) for b in seen] == [(brief["id"], "cancelled")]  # ONE-134: the app stops its work
    with pytest.raises(DBAPIError), ctx["admin"].begin() as c:
        c.execute(text("UPDATE app_briefs SET status='sent', cancelled_at=NULL, version=version+1 WHERE id=:id"),
                  {"id": brief["id"]})


def test_nc_121_03_brief_needs_an_app_that_reads_briefs_and_admin(ctx):
    tasks_only = connect(ctx, scopes=["tasks.write"])
    assert sign_in(ctx).post("/org/app-briefs", json=brief_body(tasks_only["id"])).status_code == 422
    made = connect(ctx, name="App 2")
    for bad in ({"due_on": "2020-01-01"}, {"goal_inquiries": -1}, {"title": " "}, {"budget_minor": 10**13},
                {"due_on": (date.today() + timedelta(days=400)).isoformat()}, {"extra": 1}):
        assert sign_in(ctx).post("/org/app-briefs", json=brief_body(made["id"], **bad)).status_code == 422, bad
    viewer = sign_in(ctx, "viewer")
    assert viewer.post("/org/app-briefs", json=brief_body(made["id"])).status_code == 403
    assert viewer.get("/org/app-briefs").status_code == 403
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='admin' WHERE organization_id=:a AND user_id<>:owner"), ctx)
    assert sign_in(ctx, "viewer").post("/org/app-briefs", json=brief_body(made["id"])).status_code == 201
    assert sign_in(ctx, "viewer").post(f"/org/apps/{made['id']}/scopes",
                                       json={"scopes": ["tasks.write"]}).status_code == 403  # owner only


def test_nc_121_04_one_app_never_sees_or_takes_another_apps_brief(ctx):
    first, second = connect(ctx), connect(ctx, name="App kho")
    brief = make_brief(ctx, first["id"])
    sign_in(ctx).post(f"/org/app-briefs/{brief['id']}/send")
    assert ctx["client"].get("/ext/v1/briefs", headers=as_app(ctx, second["key"])).json() == {"briefs": []}
    assert ctx["client"].post(f"/ext/v1/briefs/{brief['id']}/accept", json={"app_ref": "X-1"},
                              headers=as_app(ctx, second["key"])).status_code == 404
    # Results naming the other app's brief are kept but not tied to it.
    assert results(ctx, second["key"], [row(1, brief_id=brief["id"])]).json()["briefs"] == 0
    assert results(ctx, first["key"], [row(1, brief_id=brief["id"])]).json()["briefs"] == 1
    # Without the id, the record the app named when it accepted the brief is tied to it.
    ctx["client"].post(f"/ext/v1/briefs/{brief['id']}/accept", json={"app_ref": "C-2612-7"},
                       headers=as_app(ctx, first["key"]))
    assert results(ctx, first["key"], [row(7)]).json()["briefs"] == 1
    assert results(ctx, second["key"], [row(7)]).json()["briefs"] == 0


def test_nc_121_05_results_replace_the_months_they_cover(ctx):
    made = connect(ctx)
    m = this_month().isoformat()[:7]
    r = results(ctx, made["key"], [row(1), row(2)])
    assert r.status_code == 200 and r.json() == {"months": [m], "items": 2, "briefs": 0}
    assert results(ctx, made["key"], [row(2, metrics={"posts": 1})]).json()["items"] == 1
    with ctx["admin"].connect() as c:
        stored = c.execute(text("SELECT ext_id, metrics FROM app_results WHERE organization_id=:a"), ctx).all()
    assert [(e, dict(mx)) for e, mx in stored] == [("C-2612-2", {"posts": 1})]
    # Another month in the request does not touch rows outside it.
    prev = app_briefs.add_months(this_month(), -1).isoformat()[:7]
    assert results(ctx, made["key"], [row(3, month=prev)], months=[prev]).status_code == 200
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM app_results WHERE organization_id=:a"), ctx) == 2


@pytest.mark.parametrize("bad", [{"metrics": {"posts": "3"}}, {"metrics": {"posts": True}}, {"metrics": {"posts": -1}},
                                 {"metrics": {"posts": 1.5}}, {"metrics": {"Bad Key": 1}}, {"metrics": {"posts": 10**16}},
                                 {"month": "2020-01"}, {"kind": "Bad"}, {"id": "../x"}, {"title": " "}, {"phone": "1"}])
def test_nc_121_06_bad_results_refused(ctx, bad):
    made = connect(ctx)
    assert results(ctx, made["key"], [row(1, **bad)]).status_code == 422


def test_nc_121_07_results_key_checks(ctx):
    made = connect(ctx, scopes=["tasks.write", "briefs.read"])
    assert results(ctx, made["key"], [row(1)]).status_code == 401  # no results.write
    ctx["client"].cookies.clear()
    bad = {"Authorization": "Bearer one_app_" + "x" * 43, "content-type": "application/json"}
    assert ctx["client"].post("/ext/v1/results", content=b"{not json", headers=bad).status_code == 401
    good = connect(ctx, name="App 2")
    assert results(ctx, good["key"], [row(1)], months=["2001-01"]).status_code == 422
    assert results(ctx, good["key"], [row(1)], months=["a", "b", "c", "d"]).status_code == 422
    assert results(ctx, good["key"], [row(1), row(1)]).status_code == 422  # same record twice in a month


def test_nc_121_08_marketing_kpis_from_inquiries_and_app_results(ctx):
    month = this_month().isoformat()[:7]
    body = sign_in(ctx).get(f"/org/goals/{month}").json()
    by = {k["key"]: k for k in body["kpis"]}
    assert by["marketing.posts"]["actual"] is None and by["marketing.posts"]["status"] in ("no_target", "no_data")
    assert "marketing" not in {d["department"] for d in body["not_measured"]}
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO inquiries(id, organization_id, name, phone, source, created_by)
          VALUES (:id, :a, 'Khách thử', '0912345678', 'zalo', :owner)"""), ctx | {"id": uuid4()})
    made = connect(ctx)
    results(ctx, made["key"], [row(1), row(2, metrics={"posts": 2, "orders": 1, "revenue_minor": 500_000})])
    by = {k["key"]: k for k in sign_in(ctx).get(f"/org/goals/{month}").json()["kpis"]}
    assert by["marketing.inquiries"]["actual"] == 1
    assert (by["marketing.posts"]["actual"], by["marketing.campaign_orders"]["actual"],
            by["marketing.campaign_revenue"]["actual"]) == (5, 3, 2_000_000)
    assert by["marketing.posts"]["department"] == "marketing"


def test_nc_121_09_list_shows_progress_and_suggestions(ctx):
    made = connect(ctx)
    brief = make_brief(ctx, made["id"])
    sign_in(ctx).post(f"/org/app-briefs/{brief['id']}/send")
    results(ctx, made["key"], [row(1, brief_id=brief["id"]), row(2)])
    body = sign_in(ctx).get("/org/app-briefs").json()
    assert [b["id"] for b in body["briefs"]] == [brief["id"]]
    assert body["briefs"][0]["results"]["inquiries"] == 4 and body["briefs"][0]["app_name"] == "App marketing"
    assert [a["id"] for a in body["apps"]] == [made["id"]]
    assert len(body["results"]) == 2
    assert sign_in(ctx).get("/org/app-briefs", params={"month": "1999-01"}).status_code == 422
    r = sign_in(ctx).get("/org/app-briefs/suggest")
    assert r.status_code == 200 and isinstance(r.json()["suggestions"], list)


def test_nc_121_10_suggestions_split_the_target():
    first = date(2026, 12, 1)
    out = app_briefs.suggestions(["mực in bình tân"], ["Mực HP 12A", "Máy in Canon 2900"], first, date(2026, 12, 12), 25)
    assert [s["title"] for s in out] == ["Đẩy bán: Mực HP 12A", "Đẩy bán: Máy in Canon 2900",
                                         "Chiến dịch theo từ khóa: mực in bình tân"]
    assert {s["goal_inquiries"] for s in out} == {9} and out[0]["start_on"] == "2026-12-12"
    assert out[0]["due_on"] == "2026-12-31"
    assert app_briefs.suggestions([], [], first, date(2026, 12, 12), 25) == []
    assert app_briefs.suggestions(["x"], [], first, date(2027, 1, 2), 0) == []  # month already over
    assert app_briefs.suggestions(["x"], [], first, date(2026, 11, 2), 0)[0]["start_on"] == "2026-12-01"


def test_nc_121_11_audit_has_counts_only(ctx):
    made = connect(ctx)
    make_brief(ctx, made["id"])
    results(ctx, made["key"], [row(1, title="Chị Lan 0912345678")])
    with ctx["admin"].connect() as c:
        meta = c.execute(text("""SELECT action, metadata FROM audit_events WHERE organization_id=:a
          AND action IN ('app_brief.create', 'app_results.sync')"""), ctx).all()
        title = c.scalar(text("SELECT title FROM app_results WHERE organization_id=:a"), ctx)
    assert {a for a, _ in meta} == {"app_brief.create", "app_results.sync"}
    assert "Lan" not in str(meta) and "0912345678" not in str(meta) and "0912345678" not in title


def test_nc_121_12_downgrade_refuses_to_drop_briefs(ctx):
    made = connect(ctx)
    make_brief(ctx, made["id"])
    result = subprocess.run(["alembic", "downgrade", "069_thanhduc_api"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    raised = [line for line in result.stderr.splitlines() if line.startswith("sqlalchemy.exc.")]
    assert result.returncode != 0
    expected = ("sqlalchemy.exc.ProgrammingError: (psycopg.errors.RaiseException) "
                "app briefs, results or scopes would be lost")
    assert raised == [expected]


def test_nc_121_13_kpi_catalog_has_marketing():
    keys = {k.key for k in kpis.CATALOG}
    assert {"marketing.inquiries", "marketing.posts", "marketing.campaign_orders",
            "marketing.campaign_revenue"} <= keys


def test_nc_125_01_only_the_owner_sends_a_brief_with_a_budget(ctx):
    made = connect(ctx)
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE memberships SET role='admin' WHERE organization_id=:a AND user_id<>:owner"), ctx)
    paid = make_brief(ctx, made["id"])  # made by the owner, budget 500.000
    admin = sign_in(ctx, "viewer")  # now an admin
    drafted = admin.post("/org/app-briefs", json=brief_body(made["id"], budget_minor=10**12))
    assert drafted.status_code == 201  # an admin may draft one
    for brief in (paid, drafted.json()):
        assert sign_in(ctx, "viewer").post(f"/org/app-briefs/{brief['id']}/send").status_code == 403
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM app_briefs WHERE organization_id=:a AND status='draft'"), ctx) == 2
    free = make_brief(ctx, made["id"], budget_minor=0)
    assert sign_in(ctx, "viewer").post(f"/org/app-briefs/{free['id']}/send").json()["status"] == "sent"
    assert sign_in(ctx, "viewer").post(f"/org/app-briefs/{uuid4()}/send").status_code == 404
    assert sign_in(ctx, "viewer").post(f"/org/app-briefs/{paid['id']}/cancel").json()["status"] == "cancelled"
    assert sign_in(ctx).post(f"/org/app-briefs/{drafted.json()['id']}/send").json()["status"] == "sent"


def test_nc_125_02_an_app_replaces_only_its_own_results(ctx):
    first, second = connect(ctx), connect(ctx, name="App kho")
    assert results(ctx, first["key"], [row(1), row(2)]).status_code == 200
    assert results(ctx, second["key"], [row(1)]).status_code == 200  # same id, same month, other app
    assert results(ctx, second["key"], [row(9)]).status_code == 200  # replaces the second app's month only
    with ctx["admin"].connect() as c:
        stored = c.execute(text("""SELECT a.name, r.ext_id FROM app_results r JOIN connected_apps a ON a.id = r.app_id
            WHERE r.organization_id=:a ORDER BY 1, 2"""), ctx).all()
    assert [tuple(s) for s in stored] == [("App kho", "C-2612-9"), ("App marketing", "C-2612-1"),
                                          ("App marketing", "C-2612-2")]


def test_nc_125_03_a_draft_can_be_cancelled_and_downgrade_keeps_it(ctx):
    made = connect(ctx)
    brief = make_brief(ctx, made["id"], budget_minor=0)
    assert sign_in(ctx).post(f"/org/app-briefs/{brief['id']}/cancel").json()["status"] == "cancelled"
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT sent_at FROM app_briefs WHERE id=:id"), {"id": brief["id"]}) is None
    result = subprocess.run(["alembic", "downgrade", "070_app_results_briefs"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    raised = [line for line in result.stderr.splitlines() if line.startswith("sqlalchemy.exc.")]
    assert result.returncode != 0
    expected = ("sqlalchemy.exc.ProgrammingError: (psycopg.errors.RaiseException) "
                "cancelled draft briefs would break the old check")
    assert raised == [expected]


def test_nc_134_01_app_sees_a_sent_brief_after_it_is_cancelled(ctx):
    made = connect(ctx)
    draft, sent = make_brief(ctx, made["id"]), make_brief(ctx, made["id"], title="Đẩy bán mực Brother")
    sign_in(ctx).post(f"/org/app-briefs/{sent['id']}/send")
    for b in (draft, sent):
        assert sign_in(ctx).post(f"/org/app-briefs/{b['id']}/cancel").json()["status"] == "cancelled"
    seen = ctx["client"].get("/ext/v1/briefs", headers=as_app(ctx, made["key"])).json()["briefs"]
    assert [(b["id"], b["status"]) for b in seen] == [(sent["id"], "cancelled")]  # a draft never reached the app
    accept = ctx["client"].post(f"/ext/v1/briefs/{sent['id']}/accept", json={"app_ref": "C-1"},
                                headers=as_app(ctx, made["key"]))
    assert accept.status_code == 409
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))  # the flow trigger keeps a cancel final
        c.execute(text("UPDATE app_briefs SET cancelled_at = now() - interval '31 days' WHERE id=:id"), {"id": sent["id"]})
    assert ctx["client"].get("/ext/v1/briefs", headers=as_app(ctx, made["key"])).json() == {"briefs": []}
    other = connect(ctx, name="App kho")
    assert ctx["client"].get("/ext/v1/briefs", headers=as_app(ctx, other["key"])).json() == {"briefs": []}


def test_nc_134_02_brief_form_lists_product_names(ctx):
    from test_biz_metrics import seed_a, seed_b

    seed_a(ctx)
    seed_b(ctx)
    names = sign_in(ctx).get("/org/app-briefs").json()["products"]
    assert "Mực HP 12A" in names and "Máy in cũ" in names
    assert "Hàng của B" not in names  # another organisation's products
    assert names == sorted(set(names))
    with ctx["admin"].begin() as c:  # a deleted source's products are not offered
        c.execute(text("UPDATE data_sources SET status = 'deleted', deleted_at = now() WHERE organization_id = :a"), ctx)
    assert sign_in(ctx).get("/org/app-briefs").json()["products"] == []
