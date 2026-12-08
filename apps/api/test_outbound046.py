"""ONE-046 (ADR-0006 D2, D3, L2): owner-approved WordPress posts, per-organization sealed credentials."""
import base64
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import outbound
import outbound_wordpress as wp
import pytest
import secret_box
from approvals import create_approval
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_approvals import actx as approval_context
from test_approvals import context as auth_context
from test_approvals import make_second_admin
from test_outbound042 import audit_rows, decide, outbound_rows

context = auth_context
actx = approval_context
SITE = "https://shop.example.com"
PASSWORD = "abcd efgh ijkl mnop qrst uvwx"
MARKETING = {"drafts": [{"format": "blog", "title": "Mực in chính hãng <b>giá tốt</b>", "body": "Đoạn 1\n<script>x()</script>\n\nĐoạn 2 & hết"}]}
KEYS = secret_box.generate_keypair()


@pytest.fixture
def wctx(actx, monkeypatch):
    ctx = actx
    monkeypatch.setenv("ONE_CHANNEL_PUBLIC_KEY", KEYS[0])
    ctx["admin2"] = make_second_admin(ctx)
    ctx["report"] = uuid4()
    run = uuid4()
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""INSERT INTO task_runs(id,organization_id,task_id,attempt,worker_id,status,agent_id)
          VALUES (:id,:o,:t,1,:w,'done',:a)"""), {"id": run, "o": ctx["a"], "t": ctx["task"], "w": uuid4(), "a": ctx["agent"]})
        c.execute(text("""INSERT INTO agent_reports(id,organization_id,task_id,task_run_id,agent_id,kind,report,actual_minor)
          VALUES (:id,:o,:t,:r,:a,'marketing',CAST(:rep AS jsonb),0)"""),
          {"id": ctx["report"], "o": ctx["a"], "t": ctx["task"], "r": run, "a": ctx["agent"], "rep": json.dumps(MARKETING)})
    yield ctx
    ctx["admin2"].close()
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("outbound_actions", "approvals", "agent_reports", "task_runs", "channel_connections"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a,:b)"), {"a": ctx["a"], "b": ctx["b"]})


def connect(client, **overrides):
    body = {"site_url": SITE + "/", "username": "one-author", "app_password": PASSWORD} | overrides
    return client.post("/org/channels/wordpress", json=body)


def prepare(client, ctx, **overrides):
    draft = MARKETING["drafts"][0]
    body = {"report_id": str(ctx["report"]), "draft_index": 0, "title": draft["title"], "body": draft["body"]} | overrides
    return client.post("/org/outbound/wordpress/prepare", json=body)


def later(**delta):
    return (datetime.now(UTC) + timedelta(**delta)).replace(microsecond=0).isoformat()


class FakeSite:
    """WordPress REST API double; records every request."""

    def __init__(self, roles=("author",), create=None, posts=None, capabilities=None):
        self.roles, self.create, self.posts, self.requests = list(roles), create, posts or [], []
        self.capabilities = {"edit_posts": True, "publish_posts": True, "upload_files": True, "author": True} \
            if capabilities is None else capabilities

    def handler(self, request):
        self.requests.append(request)
        path = request.url.path
        if path == "/wp-json/wp/v2/users/me":
            return httpx.Response(200, json={"id": 7, "roles": self.roles, "capabilities": self.capabilities})
        if path == "/wp-json/wp/v2/posts" and request.method == "POST":
            if self.create is not None:
                return self.create(request)
            body = json.loads(request.content)
            post = {"id": 101, "slug": body["slug"], "status": body["status"]}
            self.posts.append(post)
            return httpx.Response(201, json=post)
        if path == "/wp-json/wp/v2/posts" and request.method == "GET":
            slug = request.url.params.get("slug")
            return httpx.Response(200, json=[p for p in self.posts if p["slug"] == slug])
        if path.startswith("/wp-json/wp/v2/posts/"):
            post_id = int(path.rsplit("/", 1)[1])
            post = next((p for p in self.posts if p["id"] == post_id), None)
            if post is None:
                return httpx.Response(404, json={})
            if request.method == "POST":
                post["status"] = json.loads(request.content)["status"]
            return httpx.Response(200, json=post)
        return httpx.Response(404, json={})

    def channel(self, ctx, **kw):
        factory = lambda host: httpx.Client(transport=httpx.MockTransport(self.handler))
        return wp.WordPressChannel(engine(), ctx["a"], KEYS[1], client_factory=factory, **kw)


def approved(ctx, **overrides):
    """Connect, prepare and approve one post; returns the approval."""
    assert connect(ctx["owner_client"]).status_code == 201
    approval = prepare(ctx["admin2"], ctx, **overrides).json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    return approval


def run(ctx, site):
    return outbound.process_next(engine(), ctx["a"], uuid4(), {"wordpress": site.channel(ctx)})


def test_nc_046_01_connection_owner_only_secret_sealed(wctx):
    ctx = wctx
    assert connect(ctx["admin2"]).status_code == 403
    result = connect(ctx["owner_client"])
    assert result.status_code == 201
    view = result.json()
    assert view["site_url"] == SITE and view["username"] == "one-author" and view["has_secret"] is True
    assert PASSWORD not in json.dumps(view) and PASSWORD not in json.dumps(ctx["admin2"].get("/org/channels").json())
    # one_app cannot read the ciphertext; the audit holds the host and key id only.
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("SELECT secret_ciphertext FROM channel_connections"))
    events = audit_rows(ctx, "channel.set")
    assert len(events) == 1 and events[0]["metadata"]["host"] == "shop.example.com"
    assert PASSWORD not in json.dumps(events[0]["metadata"])
    # The sealed secret opens only with the worker key and only for this organization and connection.
    with ctx["admin"].connect() as c:
        row = c.execute(text("SELECT id,secret_ciphertext,secret_key_id FROM channel_connections WHERE organization_id=:o"),
                        {"o": ctx["a"]}).mappings().one()
    assert secret_box.open_sealed(KEYS[1], row["secret_ciphertext"], ctx["a"], row["id"], row["secret_key_id"]) == PASSWORD
    with pytest.raises(secret_box.SecretError):
        secret_box.open_sealed(KEYS[1], row["secret_ciphertext"], ctx["b"], row["id"], row["secret_key_id"])
    # Replacing keeps one live connection; deleting removes it and its ciphertext.
    assert connect(ctx["owner_client"], username="one-editor").status_code == 201
    assert [c["username"] for c in ctx["owner_client"].get("/org/channels").json()] == ["one-editor"]
    assert ctx["admin2"].delete("/org/channels/wordpress").status_code == 403
    assert ctx["owner_client"].delete("/org/channels/wordpress").status_code == 200
    assert ctx["owner_client"].get("/org/channels").json() == []
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT count(*) FROM channel_connections WHERE organization_id=:o AND secret_ciphertext IS NOT NULL"),
                        {"o": ctx["a"]}) == 0


@pytest.mark.parametrize("change", [
    {"site_url": "http://shop.example.com"}, {"site_url": "https://shop.example.com:8443"},
    {"site_url": "https://user:pw@shop.example.com"}, {"site_url": "https://10.0.0.5"}, {"site_url": "https://localhost"},
    {"site_url": "https://shop.example.com/?x=1"}, {"site_url": "https://shop.example.com/a b"},
    {"username": "a\nb"}, {"username": "a:b"}, {"app_password": "short"}, {"app_password": "x" * 30 + "\u0000"}])
def test_nc_046_02_connection_rejects_unsafe_input(wctx, change):
    assert connect(wctx["owner_client"], **change).status_code == 422
    assert wctx["owner_client"].get("/org/channels").json() == []


def test_nc_046_03_no_key_no_connection(wctx, monkeypatch):
    monkeypatch.delenv("ONE_CHANNEL_PUBLIC_KEY")
    assert connect(wctx["owner_client"]).status_code == 503


def test_nc_046_04_prepare_and_owner_decides(wctx):
    ctx = wctx
    assert prepare(ctx["admin2"], ctx).status_code == 409  # no WordPress connection yet
    assert connect(ctx["owner_client"]).status_code == 201
    result = prepare(ctx["admin2"], ctx, body="Đoạn đã sửa")
    assert result.status_code == 201
    approval = result.json()
    payload = approval["action_payload"]
    assert approval["action_type"] == "outbound.wordpress" and approval["requested_by"] == str(ctx["agent"])
    assert payload["op"] == "publish" and payload["publish_at"] is None and wp.SLUG.fullmatch(payload["slug"])
    assert payload["source"] == {"report_id": str(ctx["report"]), "draft_index": 0, "kind": "marketing"}
    assert audit_rows(ctx, "outbound.prepare")[0]["metadata"]["edited"] is True
    assert prepare(ctx["admin2"], ctx, body="Đoạn đã sửa").status_code == 409  # same post already waiting
    assert decide(ctx["admin2"], approval["id"]).status_code == 403
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    assert [(r["channel"], r["status"]) for r in outbound_rows(ctx)] == [("wordpress", "pending")]


def test_nc_046_05_schedule_window_and_ttl_until_publish(wctx):
    ctx = wctx
    assert connect(ctx["owner_client"]).status_code == 201
    for bad in (later(minutes=5), later(days=31), "2026-01-01T00:00:00"):
        assert prepare(ctx["admin2"], ctx, publish_at=bad).status_code == 422, bad
    publish = later(days=3)
    approval = prepare(ctx["admin2"], ctx, publish_at=publish).json()
    expires = datetime.fromisoformat(approval["expires_at"])
    # L2: the approval of a scheduled post is still valid at the publish time.
    assert expires >= datetime.fromisoformat(publish) - timedelta(seconds=5)
    assert approval["action_payload"]["publish_at"].endswith("Z")
    # A scheduled time that has come too close cannot be approved any more.
    payload = approval["action_payload"] | {"publish_at": wp.format_time(datetime.now(UTC) + timedelta(minutes=3)),
                                            "slug": "bai-gan-abc123"}
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        close = create_approval(c, ctx["a"], UUID(ctx["task"]), wp.ACTION_TYPE, payload, requested_by_type="agent",
                                requested_by=ctx["agent"], ttl_hours=24)
    assert decide(ctx["owner_client"], close["id"]).status_code == 409


def test_nc_046_06_daily_limit_per_channel_and_duplicates(wctx, monkeypatch):
    ctx = wctx
    monkeypatch.setenv("OUTBOUND_WORDPRESS_DAILY_LIMIT", "1")
    monkeypatch.setenv("OUTBOUND_DAILY_LIMIT", "0")  # e-mail locked; WordPress has its own limit
    assert connect(ctx["owner_client"]).status_code == 201
    first = prepare(ctx["admin2"], ctx).json()
    second = prepare(ctx["admin2"], ctx, title="Bài khác").json()
    assert decide(ctx["owner_client"], first["id"]).status_code == 200
    assert decide(ctx["owner_client"], second["id"]).status_code == 409
    monkeypatch.setenv("OUTBOUND_WORDPRESS_DAILY_LIMIT", "5")
    # Same title and text as a post sent within 24 hours (different random slug) is a duplicate.
    again = prepare(ctx["admin2"], ctx).json()
    assert decide(ctx["owner_client"], again["id"]).status_code == 409


def test_nc_046_07_decide_needs_connection(wctx):
    ctx = wctx
    assert connect(ctx["owner_client"]).status_code == 201
    approval = prepare(ctx["admin2"], ctx).json()
    assert ctx["owner_client"].delete("/org/channels/wordpress").status_code == 200
    assert decide(ctx["owner_client"], approval["id"]).status_code == 409


def test_nc_046_08_worker_posts_escaped_text_as_scheduled(wctx):
    ctx = wctx
    publish = later(days=2)
    approved(ctx, publish_at=publish)
    site = FakeSite()
    assert run(ctx, site) == "sent"
    me, post = site.requests
    assert me.url.path == "/wp-json/wp/v2/users/me" and me.url.params["context"] == "edit"
    assert post.headers["authorization"] == "Basic " + base64.b64encode(f"one-author:{PASSWORD}".encode()).decode()
    body = json.loads(post.content)
    assert body["status"] == "future" and body["date_gmt"] == publish[:19]
    assert "<script>" not in body["content"] and "&lt;script&gt;" in body["content"]
    assert body["content"].startswith("<p>Đoạn 1<br />") and "<p>Đoạn 2 &amp; hết</p>" in body["content"]
    assert body["title"] == "Mực in chính hãng &lt;b&gt;giá tốt&lt;/b&gt;"
    row = outbound_rows(ctx)[0]
    assert row["status"] == "sent" and row["provider_message_id"] == "101"
    listed = ctx["owner_client"].get("/org/outbound").json()[0]
    assert listed["channel"] == "wordpress" and listed["op"] == "publish" and listed["publish_at"] == publish[:19] + "Z"


def test_nc_046_09_administrator_user_is_refused_before_any_write(wctx):
    ctx = wctx
    approved(ctx)
    site = FakeSite(roles=("administrator",))
    assert run(ctx, site) == "failed"
    assert [r.method for r in site.requests] == ["GET"]
    assert outbound_rows(ctx)[0]["last_error_code"] == "role_too_broad"


@pytest.mark.parametrize(("create", "posts", "expected", "code"), [
    (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("lost", request=r)), "found", "sent", None),
    (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("lost", request=r)), None, "needs_reconciliation", "delivery_unknown"),
    (lambda r: httpx.Response(502), None, "needs_reconciliation", "delivery_unknown"),
    (lambda r: httpx.Response(302, headers={"location": "https://evil.example/"}), None, "failed", "redirect_refused"),
    (lambda r: httpx.Response(401), None, "failed", "auth_failed"),
    (lambda r: (_ for _ in ()).throw(httpx.ConnectError("down", request=r)), None, "failed", "connect_failed"),
])
def test_nc_046_10_ambiguous_create_is_looked_up_never_reposted(wctx, create, posts, expected, code):
    ctx = wctx
    approval = approved(ctx)
    site = FakeSite(create=create)
    if posts == "found":
        site.posts.append({"id": 55, "slug": approval["action_payload"]["slug"], "status": "publish"})
    assert run(ctx, site) == expected
    row = outbound_rows(ctx)[0]
    assert row["last_error_code"] == code
    assert sum(1 for r in site.requests if r.method == "POST") == 1
    # Nothing is retried: the next pass finds no work.
    assert run(ctx, site) == "idle"
    if expected == "sent":
        assert row["provider_message_id"] == "55"


def test_nc_046_11_late_schedule_is_not_published(wctx):
    ctx = wctx
    approved(ctx, publish_at=later(minutes=20))
    site = FakeSite()
    channel = site.channel(ctx, now=lambda: datetime.now(UTC) + timedelta(hours=1))
    assert outbound.process_next(engine(), ctx["a"], uuid4(), {"wordpress": channel}) == "failed"
    assert outbound_rows(ctx)[0]["last_error_code"] == "schedule_passed"


def test_nc_046_12_secret_only_while_sending_own_action(wctx):
    ctx = wctx
    approved(ctx)
    key = outbound_rows(ctx)[0]["execution_key"]
    for org in (ctx["a"], ctx["b"]):
        with tenant_transaction(engine(), TenantContext(org)) as c:
            assert c.execute(text("SELECT * FROM outbound_channel_secret(:k)"), {"k": key}).first() is None
    seen = {}

    def create(request):
        with tenant_transaction(engine(), TenantContext(ctx["b"])) as c:
            seen["other_org"] = c.execute(text("SELECT * FROM outbound_channel_secret(:k)"), {"k": key}).first()
        return httpx.Response(201, json={"id": 9, "slug": "x"})

    assert run(ctx, FakeSite(create=create)) == "sent"
    assert seen["other_org"] is None


def test_nc_046_13_missing_connection_at_send_fails_closed(wctx):
    ctx = wctx
    approved(ctx)
    assert ctx["owner_client"].delete("/org/channels/wordpress").status_code == 200
    site = FakeSite()
    assert run(ctx, site) == "failed" and site.requests == []
    assert outbound_rows(ctx)[0]["last_error_code"] == "not_connected"


def test_nc_046_14_withdraw_sets_draft_with_owner_approval(wctx, monkeypatch):
    ctx = wctx
    approved(ctx, publish_at=later(days=1))
    site = FakeSite()
    assert run(ctx, site) == "sent"
    action = outbound_rows(ctx)[0]
    monkeypatch.setenv("OUTBOUND_WORDPRESS_DAILY_LIMIT", "1")  # already used today; withdrawals do not count
    result = ctx["admin2"].post(f"/org/outbound/{action['id']}/withdraw")
    assert result.status_code == 201
    approval = result.json()
    assert approval["action_payload"] == {"op": "withdraw", "post_id": 101, "target_action_id": str(action["id"]),
                                          "connection_id": action_connection(ctx)}
    assert approval["requested_by"] == str(ctx["agent"])
    assert ctx["admin2"].post(f"/org/outbound/{action['id']}/withdraw").status_code == 409
    assert decide(ctx["admin2"], approval["id"]).status_code == 403
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    assert run(ctx, site) == "sent"
    assert site.posts[0]["status"] == "draft"
    assert site.requests[-1].method == "POST" and json.loads(site.requests[-1].content) == {"status": "draft"}
    assert ctx["admin2"].post(f"/org/outbound/{action['id']}/withdraw").status_code == 409
    # Only a sent WordPress publish can be withdrawn.
    withdraw_action = outbound_rows(ctx)[1]
    assert ctx["admin2"].post(f"/org/outbound/{withdraw_action['id']}/withdraw").status_code == 404
    assert ctx["admin2"].post(f"/org/outbound/{uuid4()}/withdraw").status_code == 404


def test_nc_046_15_outbound_wordpress_is_system_only(wctx):
    ctx = wctx
    for client in (ctx["admin2"], ctx["owner_client"]):
        result = client.post("/org/approvals", json={"task_id": ctx["task"], "action_type": "outbound.wordpress",
                                                     "action_payload": {"op": "publish"}})
        assert result.status_code == 403


def test_nc_046_16_pure_helpers():
    assert wp.check_site("https://Shop.Example.com/blog/", "u") == ("https://shop.example.com/blog", "shop.example.com", "u")
    slug = wp.slugify("Mực in Đà Nẵng – giá tốt!")
    assert slug.startswith("muc-in-da-nang-gia-tot-") and wp.SLUG.fullmatch(slug)
    assert wp.slugify("!!!").startswith("bai-viet-")
    assert wp.render_html("a\r\nb\n\n\nc") == "<p>a<br />\nb</p>\n<p>c</p>"
    for bad in ({"op": "publish", "title": "t", "body": "b", "slug": "Bad Slug"},
                {"op": "publish", "title": "t\n", "body": "b", "slug": "s"},
                {"op": "publish", "title": "t", "body": "b", "slug": "s", "html": "<b>"},
                {"op": "withdraw", "post_id": "1", "target_action_id": str(uuid4())},
                {"op": "delete", "post_id": 1}):
        with pytest.raises(ValueError):
            wp.check_payload(bad)
    assert wp.daily_limit({}) == 10 and wp.daily_limit({"OUTBOUND_WORDPRESS_DAILY_LIMIT": "999"}) == 100
    assert wp.private_key({"ONE_CHANNEL_PRIVATE_KEY": "x"}) is None
    assert wp.private_key({"ONE_CHANNEL_PRIVATE_KEY": KEYS[1]}) == KEYS[1]


def action_connection(ctx):
    with ctx["admin"].connect() as c:
        return str(c.scalar(text("SELECT id FROM channel_connections WHERE organization_id=:o AND deleted_at IS NULL"),
                            {"o": ctx["a"]}))


def test_nc_062_01_shortcodes_never_reach_the_site(wctx):
    """Review #111 M1: [gallery], [embed] and plugin shortcodes in title or text are escaped."""
    ctx = wctx
    approved(ctx, title="Ưu đãi [contact-form-7 id=1]", body='Xem [gallery ids="1"]\n\n[embed]https://x.example/v[/embed]')
    site = FakeSite()
    assert run(ctx, site) == "sent"
    body = json.loads(site.requests[-1].content)
    for value in (body["title"], body["content"]):
        assert "[" not in value and "]" not in value
    assert body["title"] == "Ưu đãi &#91;contact-form-7 id=1&#93;"
    assert "&#91;gallery ids=&quot;1&quot;&#93;" in body["content"]


def test_nc_062_02_action_bound_to_its_connection(wctx):
    """Review #111 L1: an approval for site A is never posted to, or withdrawn from, a new site B."""
    ctx = wctx
    assert connect(ctx["owner_client"]).status_code == 201
    first = action_connection(ctx)
    pending = prepare(ctx["admin2"], ctx).json()
    assert pending["action_payload"]["connection_id"] == first
    # Changed before the decision: the owner cannot approve it for the new site.
    assert connect(ctx["owner_client"], site_url="https://other.example.com/").status_code == 201
    assert decide(ctx["owner_client"], pending["id"]).status_code == 409
    # Changed after the decision, before the worker: refused before any request.
    approval = prepare(ctx["admin2"], ctx, title="Bài khác").json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    assert connect(ctx["owner_client"], site_url="https://third.example.com/").status_code == 201
    site = FakeSite()
    assert run(ctx, site) == "failed" and site.requests == []
    assert outbound_rows(ctx)[0]["last_error_code"] == "connection_changed"
    # A payload without a connection is not a valid action.
    with pytest.raises(ValueError):
        wp.check_payload({k: v for k, v in approval["action_payload"].items() if k != "connection_id"})


def test_nc_062_03_withdraw_only_on_the_publishing_site(wctx):
    ctx = wctx
    approved(ctx)
    site = FakeSite()
    assert run(ctx, site) == "sent"
    action = outbound_rows(ctx)[0]
    assert connect(ctx["owner_client"], site_url="https://other.example.com/").status_code == 201
    assert ctx["admin2"].post(f"/org/outbound/{action['id']}/withdraw").status_code == 409


@pytest.mark.parametrize("capabilities", [{"edit_posts": True, "edit_users": True}, {"manage_options": True},
                                          {"install_plugins": True, "edit_posts": True}, None])
def test_nc_062_04_admin_capabilities_refused_whatever_the_role(wctx, capabilities):
    """Review #111 L2: a custom role (e.g. shop_manager with edit_users) is refused like an Administrator."""
    ctx = wctx
    approved(ctx)
    site = FakeSite(roles=("shop_manager",), capabilities=capabilities if capabilities is not None else "missing")
    assert run(ctx, site) == "failed"
    assert [r.method for r in site.requests] == ["GET"]
    assert outbound_rows(ctx)[0]["last_error_code"] == "role_too_broad"


def test_nc_062_05_failed_withdrawal_can_be_approved_again(wctx):
    """Review #111 L3: the same withdrawal is not blocked as a duplicate after it failed."""
    ctx = wctx
    approved(ctx)
    site = FakeSite()
    assert run(ctx, site) == "sent"
    action = outbound_rows(ctx)[0]
    first = ctx["admin2"].post(f"/org/outbound/{action['id']}/withdraw").json()
    assert decide(ctx["owner_client"], first["id"]).status_code == 200
    down = FakeSite(create=None)
    down.handler = lambda r: (_ for _ in ()).throw(httpx.ConnectError("down", request=r))
    assert run(ctx, down) == "failed"
    second = ctx["admin2"].post(f"/org/outbound/{action['id']}/withdraw")
    assert second.status_code == 201 and second.json()["action_hash"] == first["action_hash"]
    assert decide(ctx["owner_client"], second.json()["id"]).status_code == 200
    assert run(ctx, site) == "sent" and site.posts[0]["status"] == "draft"
