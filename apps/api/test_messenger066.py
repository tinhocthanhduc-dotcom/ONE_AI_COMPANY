"""ONE-066 PR1 (ADR-0006 D2, D3, D4, D7): Messenger inbox read source, chat drafts and owner-approved replies."""
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import facebook_messenger as fm
import httpx
import outbound
import outbound_facebook as fb
import outbound_messenger as om
import pytest
import sync
import test_finance_agent as tf
from approvals import create_approval
from customer_care_agent import chat_metrics, waiting_chats
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import sign_in
from test_customer_care054 import allow_messages, capture, cctx, template  # noqa: F401  (fixture)
from test_facebook_insights050 import add, keys  # noqa: F401  (fixture)
from test_outbound042 import audit_rows, decide, outbound_rows
from test_outbound046 import KEYS, actx, context, wctx  # noqa: F401  (fixtures)
from test_outbound049 import PAGE, TOKEN, connect
from test_sync import runs, sync_engine, yctx  # noqa: F401  (fixtures)

budget_context = tf.budget_context
model_ctx = tf.model_ctx
PSID = "24681357902468"
OTHER_PSID = "13579246801357"
NAME = "Trần Thị Nhắn Tin"
NOW = datetime.now(UTC)


def graph_time(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%S+0000")


def msg(sender, minutes_ago, text_="", name=NAME):
    who = {"id": sender, "name": "Thành Đức" if sender == PAGE else name}
    if sender != PAGE:
        who["email"] = f"{sender}@facebook.com"
    return {"id": f"m_{uuid4().hex}", "created_time": graph_time(NOW - timedelta(minutes=minutes_ago)), "from": who,
            "message": text_}


def conv(cid, messages, minutes_ago=None):
    newest = min(m_ for m_ in (minutes_ago,) if m_ is not None) if minutes_ago is not None else 1
    return {"id": cid, "updated_time": graph_time(NOW - timedelta(minutes=newest)), "messages": {"data": messages}}


def default_conversations():
    return [
        # Waiting: two customer messages after the Page's reply (newest first, as Graph answers).
        conv("t_1001", [msg(PSID, 5, "Máy in báo kẹt giấy, gọi em 0912345678"), msg(PSID, 6, "Chào shop"),
                        msg(PAGE, 60, "Dạ shop chào anh/chị"), msg(PSID, 61, "Tin cũ trước khi shop trả lời")]),
        # Answered: the Page wrote last.
        conv("t_1002", [msg(PAGE, 10, "Dạ vâng"), msg(OTHER_PSID, 20, "Cảm ơn shop")], 10),
        # A group-like conversation (two people): never stored.
        conv("t_1003", [msg(PSID, 30, "a"), msg(OTHER_PSID, 31, "b")], 30),
        # A bad id: never stored.
        conv("t 1004", [msg(PSID, 40, "x")], 40),
    ]


class FakeGraph:
    """Graph API double for /me, conversations (pages of 2) and the Send API."""

    def __init__(self, me=PAGE, conversations=None, send=None, me_status=200):
        self.me, self.me_status, self.send = me, me_status, send
        self.conversations = default_conversations() if conversations is None else conversations
        self.requests, self.sent = [], []

    def handler(self, request):
        self.requests.append(request)
        path = request.url.path
        if path == "/v25.0/me":
            if self.me_status != 200:
                return httpx.Response(self.me_status, json={"error": {"code": 190}})
            return httpx.Response(200, json={"id": self.me})
        if path == f"/v25.0/{PAGE}/conversations" and request.method == "GET":
            start = int(request.url.params.get("after") or 0)
            out = {"data": self.conversations[start:start + 2]}
            if start + 2 < len(self.conversations):
                out["paging"] = {"cursors": {"after": str(start + 2)}, "next": "https://graph.facebook.com/next"}
            return httpx.Response(200, json=out)
        if path == f"/v25.0/{PAGE}/messages" and request.method == "POST":
            if self.send is not None:
                return self.send(request)
            body = json.loads(request.content)
            self.sent.append(body)
            return httpx.Response(200, json={"recipient_id": body["recipient"]["id"], "message_id": "m_AG5Hz2Uq7tuwNEhXfYYKj8mJEM"})
        return httpx.Response(404, json={})

    def factory(self):
        return lambda: httpx.Client(transport=httpx.MockTransport(self.handler))

    def connector(self):
        return fm.make_connector(self.factory())

    def channel(self, ctx, **kw):
        return fb.FacebookPageChannel(engine(), ctx["a"], KEYS[1], client_factory=self.factory(), **({"messages": True} | kw))


def body(**extra):
    return {"kind": "facebook_messenger", "entity": "conversations", "name": "Messenger Thành Đức",
            "config": {"page_id": PAGE}, "secret": TOKEN} | extra


def sync_run(ctx, src, graph, private):
    assert ctx["client"].post(f"/org/data-sources/{src['id']}/sync").status_code == 201
    return sync.process_due(ctx["sync"], uuid4(), {"facebook_messenger": graph.connector()}, private)


def stored(ctx, src):
    with ctx["admin"].connect() as c:
        return {r["external_id"]: dict(r) for r in c.execute(text("""SELECT * FROM biz_conversations WHERE source_id=:s"""),
                                                              {"s": src["id"]}).mappings()}


# ---------------------------------------------------------------- read source

def test_nc_066_01_source_shape(yctx, keys):  # noqa: F811
    src = add(yctx, body(config={"page_id": f" {PAGE} "}))
    assert src["config"] == {"page_id": PAGE} and src["has_secret"] and src["source_ref"] is None
    for bad in (body(entity="orders"), body(secret=None), body(secret="short"), body(config={"page_id": "abc"}),
                body(config={}), body(config={"page_id": PAGE, "x": 1}), body(source_ref="x"),
                body(mapping={"external_id": "A"}),
                {"kind": "facebook_page", "entity": "conversations", "name": "x", "config": {"page_id": PAGE},
                 "secret": TOKEN}):
        assert yctx["client"].post("/org/data-sources", json=bad).status_code == 422, bad
    assert yctx["client"].post(f"/org/data-sources/{src['id']}/secret", json={"secret": "bad"}).status_code == 422
    assert yctx["client"].post(f"/org/data-sources/{src['id']}/secret", json={"secret": TOKEN}).status_code == 200
    with yctx["admin"].begin() as c, pytest.raises(Exception, match="messenger_shape"):
        c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,config,mapping,verify_code,created_by)
          VALUES (:id,:a,'facebook_messenger','conversations','x','{}','{}',:code,:o)"""),
                  {"id": uuid4(), "a": yctx["a"], "code": "ONE-" + uuid4().hex, "o": yctx["owner"]})


def test_nc_066_02_reads_waiting_conversations_masked_without_names(yctx, keys):  # noqa: F811
    graph = FakeGraph()
    src = add(yctx, body())
    assert sync_run(yctx, src, graph, keys) == {"succeeded": 1}, runs(yctx, src["id"])[-1]["error_code"]
    me, *reads = graph.requests
    assert me.url.path == "/v25.0/me" and me.headers["authorization"] == f"Bearer {TOKEN}"
    assert reads and all(r.method == "GET" and r.url.host == "graph.facebook.com" for r in graph.requests)
    assert all(TOKEN not in str(r.url) for r in graph.requests)
    assert reads[0].url.params["platform"] == "messenger"
    rows = stored(yctx, src)
    assert set(rows) == {"t_1001", "t_1002"}
    waiting = rows["t_1001"]
    assert waiting["customer_ref"] == PSID and waiting["last_page_at"] < waiting["last_customer_at"]
    # Only the messages after the Page's reply, oldest first, contacts masked.
    assert waiting["message"].startswith("Chào shop\n") and "0912345678" not in waiting["message"]
    assert "Tin cũ" not in waiting["message"] and "[REDACTED]" in waiting["message"]
    answered = rows["t_1002"]
    assert answered["message"] is None and answered["last_page_at"] > answered["last_customer_at"]
    dump = json.dumps([{k: str(v) for k, v in r.items()} for r in rows.values()], ensure_ascii=False)
    assert NAME not in dump and "@facebook.com" not in dump


def test_nc_066_03_person_token_refused_and_old_conversations_go(yctx, keys):  # noqa: F811
    src = add(yctx, body())
    assert sync_run(yctx, src, FakeGraph(me="999999999"), keys) == {"failed": 1}
    assert runs(yctx, src["id"])[-1]["error_code"] == "token_not_page"
    assert stored(yctx, src) == {}
    assert sync_run(yctx, src, FakeGraph(), keys) == {"succeeded": 1}
    with yctx["admin"].begin() as c:
        c.execute(text("UPDATE biz_conversations SET last_customer_at = now() - interval '31 days' WHERE external_id='t_1002'"))
    assert sync_run(yctx, src, FakeGraph(conversations=default_conversations()[:1]), keys) == {"succeeded": 1}
    assert set(stored(yctx, src)) == {"t_1001"}


def test_nc_066_04_paging_stops_at_old_conversations():
    old = [conv(f"t_9{n}", [msg(PSID, 60 * 24 * 9, "cũ")], 60 * 24 * 9) for n in range(2)]
    graph = FakeGraph(conversations=[*default_conversations()[:2], *old, conv("t_10", [msg(PSID, 1, "x")])])
    with graph.factory()() as client:
        rows = fm.read_page({"config": {"page_id": PAGE}, "entity": "conversations"}, TOKEN, client)
    assert [r["external_id"] for r in rows] == ["t_1001", "t_1002"]
    assert len([r for r in graph.requests if r.url.path.endswith("/conversations")]) == 2
    assert fm.check_psid("12a45") is None and fm.check_conversation_id("t_1/2") is None


# ---------------------------------------------------------------- agent drafts

def seed_conversation(ctx, minutes_ago=30, page_minutes_ago=None, message="Shop còn mực 12A không?", page=PAGE,
                      psid=PSID):
    """Rows as the sync service writes them (one_app cannot write biz_*). Returns the conversation id."""
    src, cid = uuid4(), uuid4()
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,config,mapping,status,verify_code,
            created_by,verified_at,secret_ciphertext,secret_key_id)
          VALUES (:id,:a,'facebook_messenger','conversations','m',CAST(:cfg AS jsonb),'{}'::jsonb,'active',:code,:o,now(),
            '\\x00'::bytea,'k')"""),
                  {"id": src, "a": ctx["a"], "code": "ONE-" + uuid4().hex, "o": ctx["owner"],
                   "cfg": json.dumps({"page_id": page})})
        c.execute(text("""INSERT INTO biz_conversations(id,organization_id,source_id,external_id,customer_ref,last_customer_at,
            last_page_at,message)
          VALUES (:id,:a,:s,:x,:psid,now() - make_interval(mins => :m),
            CASE WHEN CAST(:p AS int) IS NULL THEN NULL ELSE now() - make_interval(mins => CAST(:p AS int)) END,:msg)"""),
                  {"id": cid, "a": ctx["a"], "s": src, "x": f"t_{cid.hex}", "psid": psid, "m": minutes_ago,
                   "p": page_minutes_ago, "msg": message})
    return str(cid)


@pytest.fixture
def mctx(cctx):  # noqa: F811
    yield cctx
    with cctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM biz_conversations WHERE organization_id IN (:a, :b)"), cctx)
        c.execute(text("DELETE FROM data_sources WHERE organization_id IN (:a, :b) AND entity='conversations'"), cctx)


def chat_plan(**item):
    base = {"ref": "m1", "category": "price", "priority": "normal", "reply": "Dạ shop cảm ơn anh/chị đã nhắn tin.",
            "template_refs": [], "needs_owner": False, "reason": ""}
    return {"summary": "Một hội thoại Messenger đang chờ.", "items": [], "chats": [base | item], "notes": []}


def test_nc_066_05_chat_text_reaches_model_only_with_support_message(mctx, monkeypatch):
    seed_conversation(mctx)
    models = capture(monkeypatch, chat_plan())
    assert tf.run_worker(mctx)[1] is None
    # Without support_message nothing is sent to a model at all.
    assert models == [] or models[0].calls == 0
    data = tf.reports(mctx)[-1]["report"]
    assert data["chat_drafts"] == [] and "support_message" in data["summary"]
    assert data["metrics"]["messenger"] == {"waiting": 1, "window_open": 1, "window_closed": 0, "window_hours": 24}


def test_nc_066_06_chat_drafts_with_policy_never_the_id(mctx, monkeypatch):
    allow_messages(mctx)
    cid = seed_conversation(mctx)
    seed_conversation(mctx, minutes_ago=60 * 25)  # window closed: counted, not drafted
    seed_conversation(mctx, minutes_ago=30, page_minutes_ago=5)  # answered
    models = capture(monkeypatch, chat_plan())
    assert tf.run_worker(mctx)[1] is None
    prompt = models[0].prompts[0]
    assert "mực 12A" in prompt and '"m1"' in prompt and '"m2"' not in prompt
    assert PSID not in prompt and cid not in prompt
    data = tf.reports(mctx)[-1]["report"]
    (draft,) = data["chat_drafts"]
    assert draft["conversation_id"] == cid and draft["reply"].startswith("Dạ shop") and draft["window_closes_at"]
    assert data["metrics"]["messenger"]["window_closed"] == 1 and data["metrics"]["messenger"]["waiting"] == 2
    assert PSID not in json.dumps(data)
    overview = sign_in(mctx).get("/org/support").json()
    assert overview["messenger_metrics"]["waiting"] == 2 and len(overview["chats"]) == 2
    assert [c["window_open"] for c in overview["chats"]] == [True, False]
    assert PSID not in json.dumps(overview) and "customer_ref" not in json.dumps(overview)


@pytest.mark.parametrize(("case", "bad"), [
    ("unknown_chat", chat_plan(ref="m9")),
    ("unknown_template", chat_plan(template_refs=["q9"])),
    ("digits", chat_plan(reply="Giảm 50 phần trăm")),
    ("duplicate", chat_plan() | {"chats": [chat_plan()["chats"][0]] * 2}),
    ("wrong_prefix", chat_plan(ref="t1")),
])
def test_nc_066_07_invalid_chat_output_rejected(mctx, monkeypatch, case, bad):
    allow_messages(mctx)
    seed_conversation(mctx)
    models = capture(monkeypatch, bad)
    _run_id, error = tf.run_worker(mctx)
    assert error is not None, case
    assert tf.reports(mctx) == [] and models[0].calls == tf.ATTEMPTS


def test_nc_066_08_templates_fit_messenger_limit(mctx, monkeypatch):
    allow_messages(mctx)
    owner = sign_in(mctx)
    template(owner)
    template(owner, topic="Bảng giá dài", answer="Giá " + "x" * 1490)
    template(owner, topic="Bảo hành dài", answer="Bảo hành " + "y" * 1480)
    seed_conversation(mctx)
    capture(monkeypatch, chat_plan(template_refs=["q1", "q2"]))  # q1, q2: the two long answers (sorted by topic)
    assert tf.run_worker(mctx)[1] is None
    (draft,) = tf.reports(mctx)[-1]["report"]["chat_drafts"]
    assert len(draft["reply"]) <= om.MAX_MESSAGE and draft["needs_owner"] is True
    assert len(draft["templates"]) == 1 and "quá dài" in draft["reason"]


# ---------------------------------------------------------------- prepare, approve, send

CARE = {"summary": "s", "drafts": [], "review_drafts": [], "chat_drafts": []}


def care_report(ctx, conversation_id, reply="Dạ shop còn mực 12A ạ."):
    report = uuid4()
    run = uuid4()
    data = CARE | {"chat_drafts": [{"ref": "m1", "conversation_id": conversation_id, "reply": reply}]}
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""INSERT INTO task_runs(id,organization_id,task_id,attempt,worker_id,status,agent_id)
          VALUES (:id,:o,:t,(SELECT coalesce(max(attempt), 0) + 1 FROM task_runs WHERE task_id=:t),:w,'done',:a)"""),
          {"id": run, "o": ctx["a"], "t": ctx["task"], "w": uuid4(), "a": ctx["agent"]})
        c.execute(text("""INSERT INTO agent_reports(id,organization_id,task_id,task_run_id,agent_id,kind,report,actual_minor)
          VALUES (:id,:o,:t,:r,:a,'customer_care',CAST(:rep AS jsonb),0)"""),
          {"id": report, "o": ctx["a"], "t": ctx["task"], "r": run, "a": ctx["agent"], "rep": json.dumps(data)})
    return str(report)


@pytest.fixture
def sctx(wctx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OUTBOUND_MESSENGER_DAILY_LIMIT", "50")
    yield wctx
    with wctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM biz_conversations WHERE organization_id IN (:a, :b)"), wctx)
        c.execute(text("DELETE FROM data_sources WHERE organization_id IN (:a, :b) AND entity='conversations'"), wctx)


def prepare(client, report, **overrides):
    return client.post("/org/outbound/messenger/prepare",
                       json={"report_id": report, "draft_index": 0, "message": "Dạ shop còn mực 12A ạ."} | overrides)


def ready(ctx, minutes_ago=30, **seed):
    cid = seed_conversation(ctx, minutes_ago=minutes_ago, **seed)
    return cid, care_report(ctx, cid)


def send(ctx, graph, **kw):
    return outbound.process_next(engine(), ctx["a"], uuid4(), {"facebook_page": graph.channel(ctx, **kw)})


def test_nc_066_09_prepare_rules(sctx):
    ctx = sctx
    _cid, report = ready(ctx)
    assert prepare(ctx["admin2"], report).status_code == 409  # no Page connection yet
    assert connect(ctx["owner_client"]).status_code == 201
    for bad in ({"message": "x" * (om.MAX_MESSAGE + 1)}, {"message": "a\x00b"}, {"draft_index": 3},
                {"report_id": str(uuid4())}):
        assert prepare(ctx["admin2"], report, **bad).status_code in (404, 422), bad
    first = prepare(ctx["admin2"], report)
    assert first.status_code == 201, first.text
    payload = first.json()["action_payload"]
    assert payload["op"] == "message" and set(payload) == om.KEYS and PSID not in json.dumps(payload)
    assert first.json()["action_type"] == om.ACTION_TYPE and first.json()["requested_by_type"] == "agent"
    # The approval ends before the 24-hour window does.
    expires = datetime.fromisoformat(first.json()["expires_at"])
    assert datetime.now(UTC) + timedelta(hours=23) < expires < datetime.now(UTC) + timedelta(hours=23, minutes=30)
    assert prepare(ctx["admin2"], report, message="Khác").status_code == 409  # one pending per conversation
    assert decide(ctx["admin2"], first.json()["id"]).status_code == 403  # owner only
    # Window almost closed, or a conversation of another Page: refused.
    _c, late = ready(ctx, minutes_ago=24 * 60 - 5)
    assert prepare(ctx["admin2"], late).status_code == 409
    _c, other = ready(ctx, page="555555555")
    assert prepare(ctx["admin2"], other).status_code == 409
    # Not a customer_care report, or a draft without a conversation: not found.
    assert prepare(ctx["admin2"], str(ctx["report"])).status_code == 404
    event = audit_rows(ctx, "outbound.prepare")[-1]["metadata"]
    assert event["action_type"] == om.ACTION_TYPE and PSID not in json.dumps(event) and "12A" not in json.dumps(event)


def test_nc_066_10_sends_reply_only_when_enabled(sctx):
    ctx = sctx
    _cid, report = ready(ctx)
    assert connect(ctx["owner_client"]).status_code == 201
    approval = prepare(ctx["admin2"], report).json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    # Messenger switched off on the worker: the approved reply fails closed, nothing reaches Graph.
    off = FakeGraph()
    assert send(ctx, off, messages=False) == "failed" and off.requests == []
    assert outbound_rows(ctx)[-1]["last_error_code"] == "channel_disabled"
    approval = prepare(ctx["admin2"], report, message="Dạ shop còn mực 12A, anh/chị cần mấy hộp ạ?").json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    graph = FakeGraph()
    assert send(ctx, graph) == "sent"
    me, post = graph.requests
    assert me.url.path == "/v25.0/me" and post.url.path == f"/v25.0/{PAGE}/messages"
    assert post.headers["authorization"] == f"Bearer {TOKEN}" and TOKEN not in str(post.url)
    assert graph.sent == [{"recipient": {"id": PSID}, "messaging_type": "RESPONSE",
                           "message": {"text": "Dạ shop còn mực 12A, anh/chị cần mấy hộp ạ?"}}]
    row = outbound_rows(ctx)[-1]
    assert row["status"] == "sent" and row["provider_message_id"].startswith("m_")
    listed = ctx["owner_client"].get("/org/outbound").json()[0]
    assert listed["recipient"] == "Messenger" and PSID not in json.dumps(listed)


@pytest.mark.parametrize(("change", "code"), [("window", "window_closed"), ("page", "connection_changed"),
                                              ("gone", "not_found")])
def test_nc_066_11_worker_rechecks_before_sending(sctx, change, code):
    ctx = sctx
    cid, report = ready(ctx)
    assert connect(ctx["owner_client"]).status_code == 201
    approval = prepare(ctx["admin2"], report).json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        if change == "window":
            c.execute(text("UPDATE biz_conversations SET last_customer_at = now() - interval '25 hours' WHERE id=:id"), {"id": cid})
        elif change == "page":
            c.execute(text("""UPDATE data_sources SET config='{"page_id": "555555555"}' WHERE id=(SELECT source_id FROM
              biz_conversations WHERE id=:id)"""), {"id": cid})
        else:
            c.execute(text("DELETE FROM biz_conversations WHERE id=:id"), {"id": cid})
    graph = FakeGraph()
    assert send(ctx, graph) == "failed"
    assert graph.sent == [] and outbound_rows(ctx)[-1]["last_error_code"] == code


@pytest.mark.parametrize(("response", "status", "code"), [
    (lambda _r: httpx.Response(500, json={}), "needs_reconciliation", "delivery_unknown"),
    (lambda _r: httpx.Response(200, json={"recipient_id": OTHER_PSID, "message_id": "m_x"}), "needs_reconciliation",
     "delivery_unknown"),
    (lambda _r: httpx.Response(400, json={"error": {"code": 10, "error_subcode": 2018278}}), "failed", "window_closed"),
    (lambda _r: httpx.Response(400, json={"error": {"code": 551}}), "failed", "recipient_refused"),
    (lambda _r: httpx.Response(400, json={"error": {"code": 190}}), "failed", "auth_failed"),
])
def test_nc_066_12_send_outcomes_never_resent(sctx, response, status, code):
    ctx = sctx
    _cid, report = ready(ctx)
    assert connect(ctx["owner_client"]).status_code == 201
    approval = prepare(ctx["admin2"], report).json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    graph = FakeGraph(send=response)
    assert send(ctx, graph) == status
    row = outbound_rows(ctx)[-1]
    assert row["status"] == status and row["last_error_code"] == code
    assert send(ctx, FakeGraph()) == "idle"  # never sent again


def test_nc_066_13_own_daily_limit_and_duplicates(sctx, monkeypatch):
    ctx = sctx
    monkeypatch.setenv("OUTBOUND_MESSENGER_DAILY_LIMIT", "1")
    monkeypatch.setenv("OUTBOUND_FACEBOOK_DAILY_LIMIT", "1")
    assert connect(ctx["owner_client"]).status_code == 201
    _c, first = ready(ctx)
    _c, second = ready(ctx)
    a1 = prepare(ctx["admin2"], first).json()
    assert decide(ctx["owner_client"], a1["id"]).status_code == 200
    a2 = prepare(ctx["admin2"], second).json()
    assert decide(ctx["owner_client"], a2["id"]).status_code == 409  # Messenger limit reached
    # Facebook posts keep their own limit.
    post = ctx["admin2"].post("/org/outbound/facebook/prepare",
                              json={"report_id": str(ctx["report"]), "draft_index": 0, "message": "Bài mới"}).json()
    assert decide(ctx["owner_client"], post["id"]).status_code == 200
    # Same text to the same conversation within 24 hours is a duplicate even under the limit,
    # also after the customer wrote again.
    monkeypatch.setenv("OUTBOUND_MESSENGER_DAILY_LIMIT", "50")
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE biz_conversations SET last_customer_at = now() WHERE id=:id"),
                  {"id": a1["action_payload"]["conversation_id"]})
    a3 = prepare(ctx["admin2"], first).json()
    assert decide(ctx["owner_client"], a3["id"]).status_code == 409


def test_nc_066_14_kinds_bound_to_their_payload(sctx):
    ctx = sctx
    assert connect(ctx["owner_client"]).status_code == 201
    # outbound.* approvals are system-only.
    r = ctx["owner_client"].post("/org/approvals", json={"action_type": om.ACTION_TYPE, "action_payload": {"op": "message"}})
    assert r.status_code in (403, 422)
    good = {"op": "message", "conversation_id": str(uuid4()), "message": "x", "connection_id": str(uuid4()),
            "nonce": "0a1b2c3d"}
    assert om.check_payload(good)["op"] == "message"
    for bad in (good | {"op": "publish"}, good | {"recipient": PSID}, good | {"message": " "}, good | {"nonce": "x"},
                {k: v for k, v in good.items() if k != "connection_id"}):
        with pytest.raises(ValueError):
            om.check_payload(bad)
    with pytest.raises(ValueError):
        fb.check_payload(good)  # a Messenger payload is never a Facebook post
    # A Facebook post on a channel with posts switched off fails closed.
    post = ctx["admin2"].post("/org/outbound/facebook/prepare",
                              json={"report_id": str(ctx["report"]), "draft_index": 0, "message": "Bài mới"}).json()
    assert decide(ctx["owner_client"], post["id"]).status_code == 200
    graph = FakeGraph()
    assert send(ctx, graph, posts=False) == "failed" and graph.requests == []
    assert outbound_rows(ctx)[-1]["last_error_code"] == "channel_disabled"


def test_nc_066_15_decision_refused_when_window_nearly_closed(sctx):
    ctx = sctx
    cid, report = ready(ctx)
    assert connect(ctx["owner_client"]).status_code == 201
    approval = prepare(ctx["admin2"], report).json()
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE biz_conversations SET last_customer_at = now() - interval '23 hours 57 minutes' WHERE id=:id"),
                  {"id": cid})
    assert decide(ctx["owner_client"], approval["id"]).status_code == 409
    assert outbound_rows(ctx) == []



# ---------------------------------------------------------------- PR2: review #156 L1, L2

def waiting(ctx):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        return [str(r["id"]) for r in waiting_chats(c, 30)], chat_metrics(c)["waiting"]


def test_nc_066_16_one_reply_per_customer_message_until_next_sync(sctx):
    ctx = sctx
    cid, report = ready(ctx)
    assert connect(ctx["owner_client"]).status_code == 201
    a1 = prepare(ctx["admin2"], report).json()
    # Waiting for the owner: the agent leaves it alone, the page still counts it as waiting.
    assert waiting(ctx) == ([], 1)
    # A second pending reply made around prepare (two reports at once) cannot be approved after the first.
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        a2 = create_approval(c, ctx["a"], ctx["task"], om.ACTION_TYPE,
                             a1["action_payload"] | {"nonce": "0a1b2c3d", "message": "Dạ còn ạ."},
                             requested_by_type="agent", requested_by=ctx["agent"], ttl_hours=1)
    assert decide(ctx["owner_client"], a1["id"]).status_code == 200
    r = decide(ctx["owner_client"], str(a2["id"]))
    assert r.status_code == 409 and "Already answered" in r.text
    # Answered before the next sync: no new draft, no new prepare, not waiting on the support page.
    assert waiting(ctx) == ([], 0)
    assert prepare(ctx["admin2"], care_report(ctx, cid, "Khác")).status_code == 409
    overview = ctx["owner_client"].get("/org/support").json()
    assert overview["chats"] == [] and overview["messenger_metrics"]["waiting"] == 0
    # A failed reply does not count: the owner may answer again.
    assert decide(ctx["owner_client"], str(a2["id"]), "rejected").status_code == 200
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE outbound_actions SET status='failed' WHERE approval_id=:id"), {"id": a1["id"]})
    assert waiting(ctx) == ([cid], 1)
    # The customer writes again after the reply: waiting once more.
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE outbound_actions SET status='sent' WHERE approval_id=:id"), {"id": a1["id"]})
        c.execute(text("UPDATE biz_conversations SET last_customer_at = now() WHERE id=:id"), {"id": cid})
    assert waiting(ctx) == ([cid], 1)


def test_nc_066_17_deleted_source_hidden_everywhere(sctx):
    ctx = sctx
    cid, report = ready(ctx)
    assert connect(ctx["owner_client"]).status_code == 201
    overview = ctx["owner_client"].get("/org/support").json()
    assert [c["id"] for c in overview["chats"]] == [cid] and overview["messenger_metrics"]["waiting"] == 1
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("UPDATE data_sources SET deleted_at=now(), status='deleted', secret_ciphertext=NULL, "
                       "secret_key_id=NULL WHERE id=(SELECT source_id FROM biz_conversations "
                       "WHERE id=:id)"), {"id": cid})
    overview = ctx["owner_client"].get("/org/support").json()
    assert overview["chats"] == [] and overview["messenger_metrics"]["waiting"] == 0
    assert waiting(ctx) == ([], 0)
    assert prepare(ctx["admin2"], report).status_code == 404
