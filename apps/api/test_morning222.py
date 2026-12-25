"""ONE-222: the owner's approvals of the morning on one screen (DATA-CONTRACT §146)."""
# ruff: noqa: F811
import json
from uuid import uuid4

import pytest
from sqlalchemy import text
from test_app_decisions207 import case_of, dctx, ext  # noqa: F401  (fixture)
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_autonomy149 import actx, auto, propose  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)
from test_ceo_agent import (  # noqa: F401  (fixture)
    PLAN,
    budget_context,
    cctx,
    model_ctx,
    run_worker,
    subtask_approvals,
    subtasks,
    use_response,
)
from test_connected_apps114 import apps, connect, item, push  # noqa: F401  (fixture)
from test_ledger import as_role
from test_owner_requests186 import body, close, rctx  # noqa: F401  (fixture)


def morning(ctx):
    r = sign_in(ctx).get("/org/morning")
    assert r.status_code == 200, r.text
    return r.json()


def approve(ctx, kind, *ids):
    r = sign_in(ctx).post("/org/morning/approve", json={"kind": kind, "ids": [str(i) for i in ids]})
    assert r.status_code == 200, r.text
    return r.json()


def manual(ctx, title, note=None, **sets):
    """A Việc the owner opened; with `note` its person says it is done, so it waits for his acceptance."""
    owner = sign_in(ctx)
    r = owner.post("/org/cases", json={"process": "manual", "title": title, "department": "sales"})
    assert r.status_code == 201, r.text
    case = r.json()["id"]
    if note is not None:
        assert owner.post(f"/org/cases/{case}/advance", json={"to_step": "check", "note": note}).status_code == 200
    if sets:
        with ctx["admin"].begin() as c:
            c.execute(text(f"UPDATE cases SET {', '.join(f'{k}=:{k}' for k in sets)}, version=version+1 WHERE id=:id"), sets | {"id": case})
    return case


def test_nc_222_01_posts_approved_together_never_ticked_and_failures_come_back(dctx):
    made = connect(dctx)
    assert push(dctx, made["key"], [item(1, actions=["approve"]), item(2, actions=["approve"]), item(3)]).status_code == 200
    one, two, three = (case_of(dctx, f"BAI:{n}") for n in (1, 2, 3))
    posts = morning(dctx)["posts"]
    assert (posts["total"], posts["with_app"]) == (2, 0)  # the app does not allow one click on the third
    assert {i["id"] for i in posts["items"]} == {one, two}
    assert all(i["checked"] is False and i["failed"] is None for i in posts["items"])
    assert {i["link"] for i in posts["items"]} == {f"https://marketing.example.invalid/khach-hang/1/bai/{n}" for n in (1, 2)}
    assert approve(dctx, "posts", one, two, three) == {"done": 2, "skipped": 1}
    posts = morning(dctx)["posts"]
    assert (posts["total"], posts["with_app"], posts["items"]) == (0, 2, [])
    assert approve(dctx, "posts", one) == {"done": 0, "skipped": 1}  # one open decision per post
    taken = {t["item_id"]: t["id"] for t in ext(dctx, made["key"], "/ext/v1/task-decisions/take").json()["items"]}
    assert set(taken) == {"BAI:1", "BAI:2"}
    assert ext(dctx, made["key"], f"/ext/v1/task-decisions/{taken['BAI:1']}/result",
               {"ok": False, "error": "low_seo"}).status_code == 200
    with dctx["admin"].begin() as c:  # the app never answered the second one for a day
        c.execute(text("UPDATE app_task_decisions SET created_at = created_at - interval '25 hours' WHERE id=:i"),
                  {"i": taken["BAI:2"]})
    posts = morning(dctx)["posts"]
    failed = {i["id"]: i["failed"] for i in posts["items"]}
    assert posts["with_app"] == 0 and "SEO" in failed[one] and "24 giờ" in failed[two]


def test_nc_222_02_acceptance_shows_the_result_and_ticks_only_what_has_one(rctx):
    said, silent = manual(rctx, "Gọi khách cũ", "Đã gọi 5 khách, 2 khách đặt mực"), manual(rctx, "Dọn kho", "")
    doing = manual(rctx, "Đang làm dở")
    accept = morning(rctx)["accept"]
    by_id = {i["id"]: i for i in accept["items"]}
    assert accept["total"] == 2 and set(by_id) == {said, silent}
    assert (by_id[said]["result"], by_id[said]["checked"]) == ("Đã gọi 5 khách, 2 khách đặt mực", True)
    assert (by_id[silent]["result"], by_id[silent]["checked"]) == ("", False)
    assert approve(rctx, "accept", said, doing) == {"done": 1, "skipped": 1}
    with rctx["admin"].connect() as c:
        rows = {str(i): (s, o) for i, s, o in c.execute(text("SELECT id, status, outcome_code FROM cases WHERE id = ANY(:ids)"),
                                                        {"ids": [said, silent, doing]})}
    assert rows == {said: ("done", "completed"), silent: ("open", None), doing: ("open", None)}


def test_nc_222_03_only_mine_or_waiting_for_the_owner_and_exceptions_counted_apart(rctx):
    manual(rctx, "Người khác giao", "xong", assignee_id=rctx["viewer"])
    late = manual(rctx, "Người khác giao, đã nhắc 3 lần", "xong", assignee_id=rctx["viewer"], escalation=3)
    manual(rctx, "Chờ chủ quyết", escalation=3)
    data = morning(rctx)
    assert [i["id"] for i in data["accept"]["items"]] == [late]
    assert data["exceptions"] == 1


def test_nc_222_04_requests_with_their_work(rctx):
    owner = sign_in(rctx)
    first, second = (owner.post("/org/requests", json=body(title=t)).json() for t in ("Yêu cầu một", "Yêu cầu hai"))
    assert morning(rctx)["requests"]["total"] == 0
    close(rctx, first["cases"] + second["cases"][:2])
    assert sign_in(rctx).post(f"/org/cases/{second['cases'][2]}/cancel", json={"note": "Không cần nữa"}).status_code == 200
    data = morning(rctx)["requests"]
    items = {i["id"]: i for i in data["items"]}
    assert data["total"] == 2 and [w["done"] for w in items[first["id"]]["works"]] == [True] * 3
    assert items[first["id"]]["checked"] is True and items[second["id"]]["checked"] is False
    assert approve(rctx, "requests", first["id"], uuid4()) == {"done": 1, "skipped": 1}
    assert [i["id"] for i in morning(rctx)["requests"]["items"]] == [second["id"]]


def test_nc_222_05_ceo_proposals_approved_but_no_other_kind_through_this_list(cctx, monkeypatch):
    import ceo_agent
    use_response(monkeypatch, ceo_agent, PLAN)
    run_worker(cctx)
    first, second = subtask_approvals(cctx)
    with cctx["admin"].begin() as c:  # a mail waiting for approval: must be read on its own page
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE approvals SET action_type='outbound.email' WHERE id=:id"), {"id": second["id"]})
    data = morning(cctx)
    assert [(i["id"], i["title"], i["checked"]) for i in data["subtasks"]["items"]] == [
        (str(first["id"]), first["action_payload"]["title"], True)]
    assert (data["subtasks"]["total"], data["others"]) == (1, 1)
    assert approve(cctx, "subtasks", first["id"], second["id"]) == {"done": 1, "skipped": 1}
    assert len(subtasks(cctx)) == 1
    with cctx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM approvals WHERE id=:id"), {"id": second["id"]}) == "pending"


@pytest.mark.parametrize("bad", [{"kind": "others"}, {"ids": []}, {"ids": ["x"]}, {"ids": [str(uuid4())] * 2},
                                 {"ids": [str(uuid4()) for _ in range(51)]}, {"extra": 1}])
def test_nc_222_06_bad_input_refused(rctx, bad):
    r = sign_in(rctx).post("/org/morning/approve", content=json.dumps({"kind": "posts", "ids": [str(uuid4())]} | bad),
                           headers={"content-type": "application/json"})
    assert r.status_code == 422


def test_nc_222_07_owner_only_and_tenant_isolated(rctx):
    case = manual(rctx, "Việc của A", "xong")
    for role in ("admin", "operator", "viewer"):
        client = as_role(rctx, role)
        assert client.get("/org/morning").status_code == 403, role
        assert client.post("/org/morning/approve", json={"kind": "accept", "ids": [case]}).status_code == 403, role
    import morning as module
    from main import engine
    from tenant import TenantContext, tenant_transaction
    with tenant_transaction(engine(), TenantContext(rctx["b"])) as c:
        other = module.build(c, rctx["owner"])
    assert other["accept"] == {"total": 0, "items": []}


def test_nc_222_08_a_real_autonomy_rule_is_never_approved_from_the_proposals(auto):
    owner = sign_in(auto)
    assert propose(owner).status_code == 201
    [rule] = [a for a in owner.get("/org/approvals").json() if a["action_type"] == "autonomy.rule"]
    assert approve(auto, "subtasks", rule["id"]) == {"done": 0, "skipped": 1}
    [after] = [a for a in owner.get("/org/approvals").json() if a["id"] == rule["id"]]
    assert after["status"] == "pending"
    # The same payload is one its own page would approve: only the list it came from stopped it.
    r = owner.post(f"/org/approvals/{rule['id']}/decide", json={"decision": "approved"})
    assert r.status_code == 200, r.text


def test_nc_222_09_a_case_not_waiting_for_acceptance_stays_open(rctx):
    doing = manual(rctx, "Đang làm")
    plan = manual(rctx, "Xem kế hoạch tuần", process_key="week_plan", step_key="review")  # its page could close it
    assert approve(rctx, "accept", doing, plan) == {"done": 0, "skipped": 2}
    with rctx["admin"].connect() as c:
        rows = c.execute(text("SELECT status FROM cases WHERE id = ANY(CAST(:ids AS uuid[]))"), {"ids": [doing, plan]})
        assert {r.status for r in rows} == {"open"}
