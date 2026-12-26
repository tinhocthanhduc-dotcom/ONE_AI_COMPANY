"""ONE-229 (DATA-CONTRACT §153): ONE learns the owner's wording from the messages he rewrites; he approves first."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import agent_staff
import autonomy
import pytest
import wording
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_agent_staff139 import actx, case_for, drafts, enable, open_due, run, seed  # noqa: F401  (fixture)
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_autonomy149 import active_rule, auto, debts, decide, propose, rule_row  # noqa: F401  (fixture)
from test_biz_metrics import VN, Seed, mctx  # noqa: F401  (fixture)
from test_ledger import as_role

KEY = "collect.remind1"
V = {"khach": "Công ty A. Bình", "cong_ty": "Tin học Thử", "so_tien": "1.000.000 đ", "den_han": "20/12/2026"}


@pytest.fixture
def wctx(actx):  # noqa: F811
    yield actx
    with actx["admin"].begin() as c:
        c.execute(text("DELETE FROM message_wordings WHERE organization_id IN (:a, :b)"), actx)


@pytest.fixture
def wauto(auto):  # noqa: F811
    yield auto
    with auto["admin"].begin() as c:
        c.execute(text("DELETE FROM message_wordings WHERE organization_id IN (:a, :b)"), auto)


def pending(ctx):
    return ctx["client"].get("/org/agent-staff").json()["drafts"]


def rewrite_all(ctx, old, new, n=None):
    """The owner replaces `old` with `new` in n pending messages and sends them."""
    done = 0
    for d in pending(ctx)[:n]:
        assert old in d["body"], d["body"]
        r = ctx["client"].post(f"/org/agent-staff/drafts/{d['id']}/edit", json={"body": d["body"].replace(old, new)})
        assert r.status_code == 200
        r = ctx["client"].post("/org/agent-staff/drafts/decide", json={"ids": [d["id"]], "decision": "sent"})
        assert r.json()["sent"] == 1
        done += 1
    return done


def page(ctx, key=KEY):
    body = ctx["client"].get("/org/agent-staff/wordings").json()
    return next(t for t in body["templates"] if t["template"] == key)


def use(ctx, wording_id, on=True, **more):
    return ctx["client"].post(f"/org/agent-staff/wordings/{wording_id}", json={"on": on} | more)


def ready(ctx, amounts=(1_000_000, 2_000_000, 3_000_000)):
    debts(ctx, list(amounts))
    open_due(ctx)
    assert enable(ctx["client"]).json()["drafted"] == len(amounts)


def test_nc_229_01_patterns_and_changes():
    body = "Dạ chào Công ty A. Bình, Tin học Thử nhắc 1.000.000 đ đến hạn 20/12/2026. Cảm ơn ạ!"
    p = wording.pattern(body, V)
    assert p == "Dạ chào {khach}, {cong_ty} nhắc {so_tien} đến hạn {den_han}. Cảm ơn ạ!"
    assert wording.fill(p, V) == body
    assert wording.pattern("nợ 11.000.000 đ", V) == "nợ 11.000.000 đ"  # whole values only
    assert wording.changes("A. B. C.", "A. B hai. C.") == [("B.", "B hai.")]
    assert wording.changes("A. B. C.", "A. B. D. C.") == [("B.", "B. D.")]
    assert wording.changes("A. B.", "Mới. A. B.") == [("A.", "Mới. A.")]
    assert wording.changes("A. B. C.", "A. C.") == [("B.", "")]
    assert wording.changes("A. B.", "A. B.") == []
    w = [{"from_text": "B.", "to_text": "B {den_han}."}, {"from_text": "B {den_han}.", "to_text": "X."}]
    assert wording.apply("A. B. C.", w, V) == "A. X. C."
    assert wording.apply("A. B. C.", w, {}) == "A. B. C."  # no due date in this message: the template's sentence stays
    assert wording.apply("A. B. C.", w[::-1], V) == "A. X. C."  # whichever was turned on first
    grows = [{"from_text": "B.", "to_text": "B. Thêm."}, {"from_text": "A.", "to_text": "Z."}, {"from_text": "Z.", "to_text": "A."}]
    assert wording.apply("A. B.", grows, V) == "A. B. Thêm."  # each change once, also when they lead back


@pytest.mark.parametrize(("after", "code"), [
    ("Dạ {khach}, còn {so_tien}.", None), ("Dạ {khach}.", "keep"), ("Còn {so_tien}.", "keep"),
    ("Dạ {khach}, còn {so_tien}, xem abc.vn.", "link"), ("Dạ {khach}, còn {so_tien}, gọi 0912345678.", "personal"),
    ("Dạ {khach}, còn {so_tien}, giảm 50.000 đ.", "number"), ("Dạ {khach}, còn {so_tien} (1.500.000).", "number"),
    ("Dạ {khach}, còn {so_tien} trước 30/12.", "number"),
    ("Dạ {khach}, còn {so_tien} trước ngày 30 tháng 12.", "number"),
    ("Dạ {khach}, còn {so_tien}, chuyển vào 19036912345.", "number"), ("Dạ {khach}, còn {so_tien} {hang}.", "slot"),
    ("Dạ {khach}, còn {so_tien} {tien}.", "slot"), ("Chào {khach}, nợ {so_tien}.", "text"),
    ("Dạ {khach}, còn {so_tien}. " + "x" * 700, "text"), ("", "keep")])
def test_nc_229_02_what_may_become_a_template(after, code):
    assert wording.problem(KEY, "Chào {khach}, nợ {so_tien}.", after) == code


def test_nc_229_03_the_same_change_for_three_customers_is_proposed_not_applied(wctx):
    ready(wctx, (1_000_000, 2_000_000, 3_000_000, 4_000_000))
    assert rewrite_all(wctx, "Cảm ơn quý khách!", "Em cảm ơn anh chị nhiều ạ!", 2) == 2
    run(wctx)
    assert page(wctx)["wordings"] == []  # two customers are not a habit yet
    rewrite_all(wctx, "Cảm ơn quý khách!", "Em cảm ơn anh chị nhiều ạ!", 1)
    assert run(wctx)["wordings"] == 1
    [w] = page(wctx)["wordings"]
    assert (w["from"], w["to"], w["status"], w["seen"]) == ("Cảm ơn quý khách!", "Em cảm ơn anh chị nhiều ạ!", "proposed", 3)
    assert run(wctx)["wordings"] == 0
    [left] = pending(wctx)
    r = wctx["client"].post(f"/org/agent-staff/drafts/{left['id']}/redraft")
    assert r.status_code == 200 and "Cảm ơn quý khách!" in pending(wctx)[0]["body"]
    assert use(wctx, w["id"]).json()["result"] == "active"
    assert "Cảm ơn quý khách!" in pending(wctx)[0]["body"]  # a written message is left alone
    wctx["client"].post(f"/org/agent-staff/drafts/{left['id']}/redraft")
    body = pending(wctx)[0]["body"]
    assert body.endswith("Em cảm ơn anh chị nhiều ạ!") and "Khách nợ" in body and "Cảm ơn quý khách" not in body
    assert page(wctx)["sentences"][-1] == "Em cảm ơn anh chị nhiều ạ!"
    # Off: back to the template; the same change is not proposed again.
    assert use(wctx, w["id"], on=False).json()["result"] == "off"
    wctx["client"].post(f"/org/agent-staff/drafts/{left['id']}/redraft")
    assert pending(wctx)[0]["body"].endswith("Cảm ơn quý khách!")
    assert run(wctx)["wordings"] == 0 and page(wctx)["wordings"][0]["status"] == "off"


def test_nc_229_04_names_and_amounts_never_become_wording(wctx):
    ready(wctx)
    rewrite_all(wctx, "Dạ chào quý khách", "Em chào anh chị")
    run(wctx)
    [w] = page(wctx)["wordings"]
    assert "{khach}" in w["to"] and "{so_tien}" in w["to"] and "Khách nợ" not in w["to"] + w["from"]
    assert "000" not in w["to"] + w["from"]


def test_nc_229_05_owner_changes_a_sentence_himself(wctx):
    ready(wctx, (1_000_000,))
    owner = wctx["client"]
    first = page(wctx)["sentences"][0]
    post = {"template": KEY, "before": first, "after": first.replace("Dạ chào quý khách", "Chào anh chị")}
    assert owner.post("/org/agent-staff/wordings", json=post).json()["result"] == "active"
    assert owner.post("/org/agent-staff/wordings", json=post).status_code == 409  # that sentence is gone
    [d] = pending(wctx)
    owner.post(f"/org/agent-staff/drafts/{d['id']}/redraft")
    assert pending(wctx)[0]["body"].startswith("Chào anh chị Khách nợ 0")
    now = page(wctx)["sentences"][0]
    bad = owner.post("/org/agent-staff/wordings", json={"template": KEY, "before": now, "after": "Trả tiền đi."})
    assert bad.status_code == 422 and bad.json()["detail"] == "keep"
    assert owner.post("/org/agent-staff/wordings", json=post | {"template": "x"}).status_code == 422


def redraft(ctx):
    [d] = pending(ctx)
    assert ctx["client"].post(f"/org/agent-staff/drafts/{d['id']}/redraft").status_code == 200
    return pending(ctx)[0]["body"]


def rewrite(ctx, before, after):
    return ctx["client"].post("/org/agent-staff/wordings", json={"template": KEY, "before": before, "after": after})


def test_nc_229_11_the_page_shows_what_the_next_message_says(wctx):
    ready(wctx, (1_000_000,))
    old, more = "Cảm ơn quý khách!", "Cảm ơn quý khách! Em chúc anh chị vui ạ!"
    template = page(wctx)["sentences"]
    assert rewrite(wctx, old, more).status_code == 200
    for _ in range(2):  # before and after a message was written with it
        assert page(wctx)["sentences"] == [*template[:-1], old, "Em chúc anh chị vui ạ!"]
        assert redraft(wctx).count("Em chúc anh chị vui ạ!") == 1
    [w] = page(wctx)["wordings"]
    assert use(wctx, w["id"], on=False).status_code == 200
    assert page(wctx)["sentences"] == template  # off at once, although the last message still says it
    assert rewrite(wctx, "Em chúc anh chị vui ạ!", "Vui ạ!").status_code == 409
    assert rewrite(wctx, old, "Cảm ơn anh chị!").status_code == 200
    assert page(wctx)["sentences"][-1] == "Cảm ơn anh chị!" and redraft(wctx).endswith("Cảm ơn anh chị!")


def test_nc_229_12_a_change_on_a_change_survives_off_and_on(wctx):
    ready(wctx, (1_000_000,))
    assert rewrite(wctx, "Cảm ơn quý khách!", "Cảm ơn anh chị!").status_code == 200
    assert rewrite(wctx, "Cảm ơn anh chị!", "Em cảm ơn ạ!").status_code == 200
    first = next(w for w in page(wctx)["wordings"] if w["to"] == "Cảm ơn anh chị!")
    use(wctx, first["id"], on=False)
    assert redraft(wctx).endswith("Cảm ơn quý khách!")
    use(wctx, first["id"])
    assert redraft(wctx).endswith("Em cảm ơn ạ!") and page(wctx)["sentences"][-1] == "Em cảm ơn ạ!"


def test_nc_229_13_a_price_and_one_customer_are_not_a_habit(wctx, monkeypatch):
    ready(wctx, [1_000_000 + i for i in range(6)])
    rewrite_all(wctx, "Cảm ơn quý khách!", "Cảm ơn, giảm 50.000 đ!", 3)
    run(wctx)
    assert page(wctx)["wordings"] == []  # a price the owner typed is never proposed
    rewrite_all(wctx, "Cảm ơn quý khách!", "Cảm ơn anh chị!", 2)
    with wctx["admin"].begin() as c:  # five messages, all to one customer
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""UPDATE case_drafts SET facts = jsonb_set(facts, '{values,khach}', '"Một khách"'),
          body = replace(replace(body, 'giảm 50.000 đ', 'anh chị'), facts->'values'->>'khach', 'Một khách')
          WHERE organization_id=:a AND status='sent'"""), wctx)
    assert run(wctx)["wordings"] == 0 and page(wctx)["wordings"] == []
    monkeypatch.setattr(agent_staff, "MAX_BODY", 40)
    assert len(redraft(wctx)) == 40


def test_nc_229_06_use_in_other_words_and_one_change_per_sentence(wctx):
    ready(wctx)
    rewrite_all(wctx, "Cảm ơn quý khách!", "Cảm ơn anh chị!")
    run(wctx)
    [w] = page(wctx)["wordings"]
    assert use(wctx, w["id"], after="Cảm ơn anh chị nhiều!").json()["result"] == "active"
    state = {x["to"]: x["status"] for x in page(wctx)["wordings"]}
    assert state == {"Cảm ơn anh chị!": "off", "Cảm ơn anh chị nhiều!": "active"}
    assert use(wctx, w["id"]).status_code == 200  # back to ONE's version: the other one stops
    state = {x["to"]: x["status"] for x in page(wctx)["wordings"]}
    assert state == {"Cảm ơn anh chị!": "active", "Cảm ơn anh chị nhiều!": "off"}
    assert use(wctx, uuid4()).status_code == 404
    assert use(wctx, w["id"], after="Xem abc.vn").status_code == 422


def test_nc_229_07_roles_tenants_and_database_rules(wctx):
    ready(wctx)
    rewrite_all(wctx, "Cảm ơn quý khách!", "Cảm ơn anh chị!")
    run(wctx)
    [w] = page(wctx)["wordings"]
    for role in ("admin", "operator", "viewer"):
        other = as_role(wctx, role)
        assert other.get("/org/agent-staff/wordings").status_code == 403, role
        assert other.post(f"/org/agent-staff/wordings/{w['id']}", json={"on": True}).status_code == 403, role
        assert other.post("/org/agent-staff/wordings", json={"template": KEY, "before": "a", "after": "b"}).status_code == 403
    with tenant_transaction(engine(), TenantContext(wctx["b"])) as c:
        assert c.scalar(text("SELECT count(*) FROM message_wordings")) == 0
        with pytest.raises(wording.WordingError):
            wording.decide(c, wctx["b"], w["id"], True, user_id=wctx["owner"])
    with (pytest.raises(DBAPIError, match="permission denied"),
          tenant_transaction(engine(), TenantContext(wctx["a"])) as c):
        c.execute(text("UPDATE message_wordings SET to_text='khác'"))
    with wctx["admin"].begin() as c, pytest.raises(DBAPIError, match="facts cannot change"):
        c.execute(text("UPDATE case_drafts SET facts=NULL WHERE organization_id=:a AND status='sent'"), wctx)


def test_nc_229_08_dropped_often_is_flagged(wctx):
    ready(wctx, [1_000_000 + i for i in range(5)])
    ids = [d["id"] for d in pending(wctx)]
    assert page(wctx)["often_dropped"] is False
    wctx["client"].post("/org/agent-staff/drafts/decide", json={"ids": ids, "decision": "skip"})
    t = page(wctx)
    assert t["often_dropped"] is True and (t["sent"], t["skipped"]) == (0, 5)


def test_nc_229_09_a_change_stops_the_rule_until_approved_again(wauto):
    ready(wauto, (1_000_000,))
    owner = wauto["client"]
    before = autonomy.current_hashes("collect_remind")
    with tenant_transaction(engine(), TenantContext(wauto["a"])) as c:
        assert autonomy.live_hashes(c, "collect_remind") == before  # nothing approved: rules made earlier keep running
    waiting = propose(owner).json()
    rule = active_rule(wauto)
    assert run(wauto)["auto"] == 1
    post = {"template": KEY, "before": "Cảm ơn quý khách!", "after": "Cảm ơn anh chị!"}
    assert owner.post("/org/agent-staff/wordings", json=post).status_code == 200
    run(wauto)
    row = rule_row(wauto, rule)
    assert (row["status"], row["stopped_reason"]) == ("paused", "template_changed")
    [a] = [x for x in owner.get("/org/approvals").json()
           if x["action_type"] == "autonomy.rule" and x["id"] == str(rule_row(wauto, waiting["id"])["approval_id"])]
    assert decide(owner, a["id"]).status_code == 409  # approved text is not today's text
    # A new rule takes the message in the approved wording.
    [d] = pending(wauto)
    owner.post(f"/org/agent-staff/drafts/{d['id']}/redraft")
    active_rule(wauto)
    with tenant_transaction(engine(), TenantContext(wauto["a"])) as c:
        draft = c.execute(text("""SELECT d.body, d.template_key, c.* FROM case_drafts d JOIN cases c ON c.id=d.case_id""")).mappings().one()
        assert draft["body"].endswith("Cảm ơn anh chị!") and autonomy._unchanged(c, draft)


def test_nc_229_10_every_template_keeps_its_text_without_changes(wctx):
    assert set(wording.TITLES) == {k for k, _r in agent_staff.TEMPLATES.values()}
    seed(wctx)
    with wctx["admin"].begin() as c:
        s = Seed(c, wctx["a"], wctx["owner"], entity="customers", synced=datetime.now(UTC))
        buyer = s.row("biz_customers", display_name="Anh Thử  Hai")
    due = datetime.now(VN).date() - timedelta(days=6)
    with tenant_transaction(engine(), TenantContext(wctx["a"])) as c:
        debt = c.scalar(text("SELECT id FROM biz_receivables"))
        for (process, step), (key, render) in agent_staff.TEMPLATES.items():
            if process == "review_ask":
                continue
            row = {"process_key": process, "step_key": step,
                   "subject_type": "receivable" if process == "collect" else "customer",
                   "subject_ref": str(debt if process == "collect" else buyer)}
            body, facts = wording.write(c, key, render, row)
            assert body == render(c, row) and "{khach}" in facts, key
            if key == "collect.remind2":
                assert "{qua_han}" in facts and "{den_han}" in facts and due.strftime("%d/%m/%Y") in facts
