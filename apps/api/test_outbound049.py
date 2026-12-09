"""ONE-049 (ADR-0006 D2, D3, L1, L2): owner-approved Facebook Page posts with a sealed Page token."""
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs
from uuid import uuid4

import egress
import httpx
import outbound
import outbound_facebook as fb
import pytest
import secret_box
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_outbound042 import audit_rows, decide, outbound_rows
from test_outbound046 import KEYS, actx, context, later, wctx  # noqa: F401  (fixtures)

PAGE = "102938475610"
TOKEN = "EAAB" + "x" * 120


def connect(client, **overrides):
    return client.post("/org/channels/facebook", json={"page_id": PAGE, "page_name": "Thành Đức", "access_token": TOKEN} | overrides)


def prepare(client, ctx, **overrides):
    body = {"report_id": str(ctx["report"]), "draft_index": 0, "message": "Mực in chính hãng\n\nGọi ngay!"} | overrides
    return client.post("/org/outbound/facebook/prepare", json=body)


def approved(ctx, **overrides):
    assert connect(ctx["owner_client"]).status_code == 201
    approval = prepare(ctx["admin2"], ctx, **overrides).json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200, approval
    return approval


class FakeGraph:
    """Graph API double; records every request."""

    def __init__(self, me=PAGE, create=None, feed=None, scheduled=None, delete=None, me_status=200):
        self.me, self.create, self.delete, self.me_status = me, create, delete, me_status
        self.feed, self.scheduled, self.requests, self.posts = feed or [], scheduled or [], [], {}

    def handler(self, request):
        self.requests.append(request)
        path = request.url.path
        if path == "/v25.0/me":
            if self.me_status != 200:
                return httpx.Response(self.me_status, json={"error": {"code": 190}})
            return httpx.Response(200, json={"id": self.me})
        if path == f"/v25.0/{PAGE}/feed" and request.method == "POST":
            if self.create is not None:
                return self.create(request)
            post_id = f"{PAGE}_{700 + len(self.posts)}"
            self.posts[post_id] = parse_qs(request.content.decode())
            return httpx.Response(200, json={"id": post_id})
        if path == f"/v25.0/{PAGE}/feed":
            return httpx.Response(200, json={"data": self.feed})
        if path == f"/v25.0/{PAGE}/scheduled_posts":
            return httpx.Response(200, json={"data": self.scheduled})
        if request.method == "DELETE":
            if self.delete is not None:
                return self.delete(request)
            self.posts.pop(path.rsplit("/", 1)[1], None)
            return httpx.Response(200, json={"success": True})
        if request.method == "GET" and path.startswith(f"/v25.0/{PAGE}_"):
            if path.rsplit("/", 1)[1] in self.posts:
                return httpx.Response(200, json={"id": path.rsplit("/", 1)[1]})
            return httpx.Response(400, json={"error": {"code": 100}})
        return httpx.Response(404, json={})

    def channel(self, ctx, **kw):
        factory = lambda: httpx.Client(transport=httpx.MockTransport(self.handler))
        return fb.FacebookPageChannel(engine(), ctx["a"], KEYS[1], client_factory=factory, **kw)


def run(ctx, graph, **kw):
    return outbound.process_next(engine(), ctx["a"], uuid4(), {"facebook_page": graph.channel(ctx, **kw)})


def connection_id(ctx):
    with ctx["admin"].connect() as c:
        return str(c.scalar(text("""SELECT id FROM channel_connections WHERE organization_id=:o AND channel='facebook_page'
          AND deleted_at IS NULL"""), {"o": ctx["a"]}))


def test_nc_049_01_connection_owner_only_token_sealed(wctx):  # noqa: F811
    ctx = wctx
    assert connect(ctx["admin2"]).status_code == 403
    for bad in ({"page_id": "abc"}, {"page_id": "12"}, {"access_token": "short"}, {"access_token": "x y" * 30},
                {"page_name": "<b>x</b>"}):
        assert connect(ctx["owner_client"], **bad).status_code == 422, bad
    result = connect(ctx["owner_client"])
    assert result.status_code == 201
    view = result.json()
    assert view["page_id"] == PAGE and view["page_name"] == "Thành Đức" and view["has_secret"]
    assert TOKEN not in json.dumps(view) and TOKEN not in json.dumps(ctx["admin2"].get("/org/channels").json())
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("SELECT secret_ciphertext FROM channel_connections"))
    event = audit_rows(ctx, "channel.set")[-1]
    assert event["metadata"]["channel"] == "facebook_page" and TOKEN not in json.dumps(event["metadata"])
    with ctx["admin"].connect() as c:
        row = c.execute(text("""SELECT id,secret_ciphertext,secret_key_id FROM channel_connections WHERE organization_id=:o
          AND channel='facebook_page'"""), {"o": ctx["a"]}).mappings().one()
    assert secret_box.open_sealed(KEYS[1], row["secret_ciphertext"], ctx["a"], row["id"], row["secret_key_id"]) == TOKEN
    # WordPress and Facebook connections live side by side; deleting one leaves the other.
    assert ctx["owner_client"].delete("/org/channels/facebook").status_code == 200
    assert ctx["owner_client"].delete("/org/channels/facebook").status_code == 404


def test_nc_049_02_prepare_rules(wctx):  # noqa: F811
    ctx = wctx
    assert prepare(ctx["admin2"], ctx).status_code == 409  # no connection yet
    assert connect(ctx["owner_client"]).status_code == 201
    for bad in ({"message": "x" * (fb.MAX_MESSAGE + 1)}, {"message": "a\x00b"}, {"publish_at": later(minutes=5)},
                {"publish_at": later(days=31)}, {"draft_index": 9}):
        assert prepare(ctx["admin2"], ctx, **bad).status_code in (404, 422), bad
    first = prepare(ctx["admin2"], ctx, publish_at=later(days=3))
    assert first.status_code == 201
    payload = first.json()["action_payload"]
    assert payload["op"] == "publish" and payload["connection_id"] == connection_id(ctx) and fb.NONCE.fullmatch(payload["nonce"])
    # Valid until the publish time (L2).
    expires = datetime.fromisoformat(first.json()["expires_at"])
    assert expires > datetime.now(UTC) + timedelta(days=2, hours=23)
    assert prepare(ctx["admin2"], ctx, publish_at=later(days=3)).status_code == 409  # same text pending
    assert decide(ctx["admin2"], first.json()["id"]).status_code == 403  # owner only


def test_nc_049_03_posts_scheduled_with_page_token_only(wctx):  # noqa: F811
    ctx = wctx
    publish = later(days=2)
    approved(ctx, publish_at=publish)
    graph = FakeGraph()
    assert run(ctx, graph) == "sent"
    me, post = graph.requests
    assert me.url.path == "/v25.0/me" and me.headers["authorization"] == f"Bearer {TOKEN}"
    assert all(r.url.host == "graph.facebook.com" for r in graph.requests)
    assert "access_token" not in str(post.url) and TOKEN not in post.content.decode()
    form = parse_qs(post.content.decode())
    assert form["message"] == ["Mực in chính hãng\n\nGọi ngay!"] and form["published"] == ["false"]
    expected = datetime.fromisoformat(publish).timestamp()
    assert form["scheduled_publish_time"] == [str(int(expected))]
    row = outbound_rows(ctx)[0]
    assert row["status"] == "sent" and row["provider_message_id"] == f"{PAGE}_700"
    listed = ctx["owner_client"].get("/org/outbound").json()[0]
    assert listed["channel"] == "facebook_page" and listed["recipient"] == "Facebook"


def test_nc_049_04_person_token_refused_before_any_write(wctx):  # noqa: F811
    ctx = wctx
    approved(ctx)
    graph = FakeGraph(me="55500011122")  # a person's id: a user token, not the Page's
    assert run(ctx, graph) == "failed"
    assert [r.method for r in graph.requests] == ["GET"]
    assert outbound_rows(ctx)[0]["last_error_code"] == "token_not_page"


def test_nc_049_05_expired_token_fails_closed(wctx):  # noqa: F811
    ctx = wctx
    approved(ctx)
    graph = FakeGraph(me_status=400)
    assert run(ctx, graph) == "failed" and [r.method for r in graph.requests] == ["GET"]
    assert outbound_rows(ctx)[0]["last_error_code"] == "auth_failed"


@pytest.mark.parametrize(("create", "found", "expected", "code"), [
    (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("lost", request=r)), 1, "sent", None),
    (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("lost", request=r)), 0, "needs_reconciliation", "delivery_unknown"),
    (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("lost", request=r)), 2, "needs_reconciliation", "delivery_unknown"),
    (lambda r: httpx.Response(500, json={}), 0, "needs_reconciliation", "delivery_unknown"),
    (lambda r: httpx.Response(400, json={"error": {"code": 200}}), 0, "failed", "permission_missing"),
    (lambda r: httpx.Response(400, json={"error": {"code": 32}}), 0, "failed", "rate_limited"),
    (lambda r: httpx.Response(302, headers={"location": "https://evil.example/"}), 0, "failed", "redirect_refused"),
    (lambda r: (_ for _ in ()).throw(httpx.ConnectError("down", request=r)), 0, "failed", "connect_failed"),
])
def test_nc_049_06_ambiguous_create_is_looked_up_never_reposted(wctx, create, found, expected, code):  # noqa: F811
    ctx = wctx
    approval = approved(ctx)
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S+0000")
    message = approval["action_payload"]["message"]
    feed = [{"id": f"{PAGE}_9{i}", "message": message, "created_time": now} for i in range(found)]
    feed.append({"id": f"{PAGE}_80", "message": "bài khác", "created_time": now})
    graph = FakeGraph(create=create, feed=feed)
    assert run(ctx, graph) == expected
    row = outbound_rows(ctx)[0]
    assert row["last_error_code"] == code
    assert sum(1 for r in graph.requests if r.method == "POST") == 1
    assert run(ctx, graph) == "idle"
    if expected == "sent":
        assert row["provider_message_id"] == f"{PAGE}_90"


def test_nc_049_07_late_or_near_schedules(wctx):  # noqa: F811
    ctx = wctx
    approved(ctx, publish_at=later(minutes=30))
    # Worker stopped past the time: not published late.
    late = FakeGraph()
    assert run(ctx, late, now=lambda: datetime.now(UTC) + timedelta(hours=1)) == "failed"
    assert outbound_rows(ctx)[0]["last_error_code"] == "schedule_passed"
    # Closer than Facebook's 10 minutes: posted now instead of refused by Facebook.
    approved(ctx, publish_at=later(minutes=40), message="Bài thứ hai")
    near = FakeGraph()
    assert run(ctx, near, now=lambda: datetime.now(UTC) + timedelta(minutes=35)) == "sent"
    form = parse_qs(near.requests[-1].content.decode())
    assert "scheduled_publish_time" not in form and "published" not in form


def test_nc_049_08_bound_to_connection(wctx):  # noqa: F811
    ctx = wctx
    assert connect(ctx["owner_client"]).status_code == 201
    pending = prepare(ctx["admin2"], ctx).json()
    assert connect(ctx["owner_client"], page_id="1029384756999").status_code == 201
    assert decide(ctx["owner_client"], pending["id"]).status_code == 409
    approval = prepare(ctx["admin2"], ctx, message="Bài khác").json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    assert connect(ctx["owner_client"]).status_code == 201
    graph = FakeGraph()
    assert run(ctx, graph) == "failed" and graph.requests == []
    assert outbound_rows(ctx)[0]["last_error_code"] == "connection_changed"


def test_nc_049_09_withdraw_deletes_with_owner_approval(wctx, monkeypatch):  # noqa: F811
    ctx = wctx
    approved(ctx, publish_at=later(days=1))
    graph = FakeGraph()
    assert run(ctx, graph) == "sent"
    action = outbound_rows(ctx)[0]
    monkeypatch.setenv("OUTBOUND_FACEBOOK_DAILY_LIMIT", "1")  # used today; withdrawals do not count
    result = ctx["admin2"].post(f"/org/outbound/{action['id']}/withdraw")
    assert result.status_code == 201
    approval = result.json()
    assert approval["action_payload"] == {"op": "withdraw", "post_id": f"{PAGE}_700", "target_action_id": str(action["id"]),
                                          "connection_id": connection_id(ctx)}
    assert ctx["admin2"].post(f"/org/outbound/{action['id']}/withdraw").status_code == 409
    assert decide(ctx["admin2"], approval["id"]).status_code == 403
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    assert run(ctx, graph) == "sent"
    assert graph.requests[-1].method == "DELETE" and graph.posts == {}


def test_nc_049_10_withdraw_never_touches_another_page(wctx):  # noqa: F811
    ctx = wctx
    graph = FakeGraph()
    channel = graph.channel(ctx)
    channel._connection = lambda _key, _cid: (PAGE, TOKEN)
    payload = {"op": "withdraw", "post_id": "99999999_1", "target_action_id": str(uuid4()), "connection_id": str(uuid4())}
    with pytest.raises(fb.RejectedDelivery) as exc:
        channel.send(uuid4(), payload)
    assert exc.value.code == "connection_changed"
    assert not any(r.method == "DELETE" for r in graph.requests)


def test_nc_049_11_system_only_and_guard():
    for url in ("https://evil.invalid/x", "https://graph.facebook.com:8443/x", "http://graph.facebook.com/x"):
        with pytest.raises(egress.EgressError):
            egress.check_url(url, fb.HOSTS)
    assert frozenset({"graph.facebook.com"}) == fb.HOSTS
    for bad in ({"op": "publish", "message": "m", "connection_id": str(uuid4())},
                {"op": "publish", "message": "m", "connection_id": str(uuid4()), "nonce": "zz"},
                {"op": "publish", "message": "m", "connection_id": str(uuid4()), "nonce": "0011aabb", "link": "x"},
                {"op": "withdraw", "post_id": "1_2", "target_action_id": str(uuid4()), "connection_id": str(uuid4())}):
        with pytest.raises(ValueError):
            fb.check_payload(bad)


def test_nc_049_12_outbound_facebook_is_system_only(wctx):  # noqa: F811
    ctx = wctx
    for client in (ctx["admin2"], ctx["owner_client"]):
        result = client.post("/org/approvals", json={"task_id": ctx["task"], "action_type": "outbound.facebook_page",
                                                     "action_payload": {"op": "publish"}})
        assert result.status_code == 403


def test_nc_049_13_facebook_daily_limit_is_its_own(wctx, monkeypatch):  # noqa: F811
    # Review #120 L1: Facebook counts against OUTBOUND_FACEBOOK_DAILY_LIMIT, not the e-mail limit.
    ctx = wctx
    monkeypatch.setenv("OUTBOUND_FACEBOOK_DAILY_LIMIT", "1")
    monkeypatch.setenv("OUTBOUND_DAILY_LIMIT", "30")
    assert connect(ctx["owner_client"]).status_code == 201
    first = prepare(ctx["admin2"], ctx).json()
    second = prepare(ctx["admin2"], ctx, message="Bài khác hẳn").json()
    assert decide(ctx["owner_client"], first["id"]).status_code == 200
    assert decide(ctx["owner_client"], second["id"]).status_code == 409
    monkeypatch.setenv("OUTBOUND_FACEBOOK_DAILY_LIMIT", "5")
    assert decide(ctx["owner_client"], second["id"]).status_code == 200


def test_nc_049_14_same_message_within_24h_is_duplicate(wctx, monkeypatch):  # noqa: F811
    # Review #120 L2: the nonce changes the hash, so the same text is caught by comparing the message.
    ctx = wctx
    monkeypatch.setenv("OUTBOUND_FACEBOOK_DAILY_LIMIT", "5")
    assert connect(ctx["owner_client"]).status_code == 201
    first = prepare(ctx["admin2"], ctx).json()
    assert decide(ctx["owner_client"], first["id"]).status_code == 200
    again = prepare(ctx["admin2"], ctx)
    assert again.status_code == 201, again.text
    assert decide(ctx["owner_client"], again.json()["id"]).status_code == 409
    # A failed post does not block sending the same text again.
    assert run(ctx, FakeGraph(me_status=400)) == "failed"
    assert decide(ctx["owner_client"], again.json()["id"]).status_code == 200


@pytest.mark.parametrize("feed_status, expected", [(200, "sent"), (400, "needs_reconciliation")])
def test_nc_049_15_ambiguous_withdraw_needs_readable_page(wctx, feed_status, expected):  # noqa: F811
    # Review #120 L3: code 100 also means "missing permissions"; only trust it when the Page is still readable.
    ctx = wctx
    approved(ctx, publish_at=later(days=1))
    graph = FakeGraph()
    assert run(ctx, graph) == "sent"
    action = outbound_rows(ctx)[0]
    approval = ctx["admin2"].post(f"/org/outbound/{action['id']}/withdraw").json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200

    def lost(request):
        graph.posts.pop(request.url.path.rsplit("/", 1)[1], None)
        return httpx.Response(502, json={})
    graph.delete = lost
    original = graph.handler

    def handler(request):
        if request.method == "GET" and request.url.path == f"/v25.0/{PAGE}/feed" and feed_status != 200:
            return httpx.Response(feed_status, json={"error": {"code": 100, "error_subcode": 33}})
        return original(request)
    graph.handler = handler
    assert run(ctx, graph) == expected
