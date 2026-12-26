"""ONE-230 (DATA-CONTRACT §154): pages with nothing on them are named in /me, for admins and owners only."""
import menu
import pytest
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)
from test_ledger import as_role


@pytest.fixture
def app_of(mctx):  # noqa: F811
    def add(org):
        with mctx["admin"].begin() as c:
            c.execute(text("DELETE FROM connected_apps WHERE organization_id IN (:a, :b)"), mctx)
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("""INSERT INTO connected_apps(id, organization_id, name, department, base_url, key_hash,
                key_hint, scopes, created_by) VALUES (gen_random_uuid(), :org, 'App', 'sales', 'https://app.invalid',
                md5(random()::text) || md5(random()::text), 'abcd', ARRAY['tasks.write'], :owner)"""),
                      {"org": mctx[org], "owner": mctx["owner"]})
    yield add
    with mctx["admin"].begin() as c:
        c.execute(text("DELETE FROM connected_apps WHERE organization_id IN (:a, :b)"), mctx)


def unused(client):
    return set(client.get("/me").json()["unused"])


def test_nc_230_01_a_page_comes_back_with_its_first_row(mctx, app_of):  # noqa: F811
    owner = mctx["client"]
    before = unused(owner)
    assert before <= set(menu.PAGES) and {"/messages", "/app-work", "/channel-board", "/support"} <= before
    app_of("b")
    assert unused(owner) == before  # another organization's app does not count
    app_of("a")
    assert before - unused(owner) == {"/messages", "/app-work", "/channel-board"}


def test_nc_230_02_staff_get_nothing(mctx):  # noqa: F811
    assert unused(as_role(mctx, "operator")) == set() and unused(as_role(mctx, "viewer")) == set()
    assert "/support" in unused(as_role(mctx, "admin"))
