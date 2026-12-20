"""ONE-203 (ADR-0009 D2.3, chỗ chồng 5): an app holding "channels.public" is the only sender on the public channels."""
import connected_apps
import pytest
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_outbound042 import decide, outbound_rows
from test_outbound046 import FakeSite, actx, connect, context, prepare, run, wctx  # noqa: F401  (fixtures)


@pytest.fixture
def hctx(wctx):  # noqa: F811
    yield wctx
    with wctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM connected_apps WHERE organization_id IN (:a, :b)"), {"a": wctx["a"], "b": wctx["b"]})


def add_app(ctx, scopes):
    r = ctx["owner_client"].post("/org/apps", json={"name": "App marketing", "department": "marketing",
                                                     "base_url": "https://marketing.example.invalid/", "scopes": scopes})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def set_scopes(ctx, app_id, scopes):
    assert ctx["owner_client"].post(f"/org/apps/{app_id}/scopes", json={"scopes": scopes}).status_code == 200


def test_nc_203_01_held_channel_refuses_new_posts(hctx):
    ctx = hctx
    assert connect(ctx["owner_client"]).status_code == 201
    app_id = add_app(ctx, ["tasks.write", "channels.public"])
    r = prepare(ctx["admin2"], ctx)
    assert r.status_code == 409 and r.json()["detail"] == "App holds this channel"
    with ctx["admin"].begin() as c:
        assert c.scalar(text("SELECT count(*) FROM approvals WHERE organization_id=:a AND action_type='outbound.wordpress'"),
                        {"a": ctx["a"]}) == 0
    # Taking the scope back gives the channel back to ONE.
    set_scopes(ctx, app_id, ["tasks.write"])
    assert prepare(ctx["admin2"], ctx).status_code == 201


def test_nc_203_02_action_approved_before_is_not_sent(hctx):
    ctx = hctx
    assert connect(ctx["owner_client"]).status_code == 201
    approval = prepare(ctx["admin2"], ctx).json()
    assert decide(ctx["owner_client"], approval["id"]).status_code == 200
    add_app(ctx, ["channels.public"])
    site = FakeSite()
    assert run(ctx, site) == "failed"
    assert site.requests == []
    row = outbound_rows(ctx)[0]
    assert row["status"] == "failed" and row["last_error_code"] == "app_holds_channel"
    with ctx["admin"].begin() as c:
        assert c.scalar(text("""SELECT count(*) FROM audit_events WHERE organization_id=:a AND action='outbound.result'
          AND metadata->>'status'='failed'"""), {"a": ctx["a"]}) == 1


def test_nc_203_03_only_public_channels_and_other_org_untouched(hctx):
    ctx = hctx
    add_app(ctx, ["channels.public"])
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        assert {ch for ch in ("wordpress", "facebook_page", "brevo", "email", "zalo", "post")
                if connected_apps.holds_channel(c, ch)} == {"wordpress", "facebook_page", "brevo"}
    with tenant_transaction(engine(), TenantContext(ctx["b"])) as c:
        assert not connected_apps.holds_channel(c, "wordpress")


def test_nc_203_04_revoked_app_holds_nothing(hctx):
    ctx = hctx
    app_id = add_app(ctx, ["channels.public"])
    assert ctx["owner_client"].post(f"/org/apps/{app_id}/revoke").status_code in (200, 204)
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        assert not connected_apps.holds_channel(c, "facebook_page")
