"""ONE-124 (ONE-123 PR2): the app API source becomes the primary source, keeping the ids of the database rows."""
# ruff: noqa: F811
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
import thanhduc_api
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401
from test_sync import runs, sync_engine, yctx  # noqa: F401
from test_thanhduc_api123 import HOST, KEY, PORT, FakeApp, add, body, keys, run  # noqa: F401


def pg_source(ctx, entity, org=None, status="active"):
    sid = uuid4()
    with ctx["admin"].begin() as c:
        c.execute(text("""INSERT INTO data_sources(id,organization_id,kind,entity,name,config,mapping,verify_code,created_by,
            secret_ciphertext,secret_key_id,status,verified_at)
          VALUES (:id,:org,'postgres_ro',:e,:n,'{"host":"deploy-db-1","port": 5432,"database":"td"}','{}',:code,:o,
            '\\x00','k1',:st,now())"""),
                  {"id": sid, "org": org or ctx["a"], "e": entity, "n": f"PG {entity}", "code": "ONE-" + uuid4().hex,
                   "o": ctx["owner"], "st": status})
    return sid


def biz(ctx, table, source, **values):
    rid = uuid4()
    cols = {"id": rid, "organization_id": ctx["a"], "source_id": source} | values
    with ctx["admin"].begin() as c:
        c.execute(text(f"INSERT INTO {table}({', '.join(cols)}) VALUES ({', '.join(':' + k for k in cols)})"), cols)
    return rid


def verified(ctx, src):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET status='active', verified_at=now() WHERE id=:s"), {"s": src["id"]})


def test_nc_124_01_promote_keeps_row_ids_and_retires_database_sources(yctx, keys):
    old_orders, old_lines, other = pg_source(yctx, "orders"), pg_source(yctx, "order_lines"), pg_source(yctx, "customers", status="paused")
    order = biz(yctx, "biz_orders", old_orders, external_id="101", ordered_at=datetime(2026, 12, 10, tzinfo=UTC),
                total_minor=400000, status="da_chot")
    line = biz(yctx, "biz_order_lines", old_lines, external_id="101:1", order_id=order, quantity=2, unit_price_minor=200000,
               line_total_minor=400000)
    api = add(yctx, body("orders"))
    verified(yctx, api)
    r = yctx["client"].post(f"/org/data-sources/{api['id']}/promote")
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["replaced"], out["rows_moved"], out["config"]["mode"]) == (2, 2, "primary")
    with yctx["admin"].connect() as c:
        assert c.execute(text("SELECT id, source_id FROM biz_orders WHERE external_id='101' AND organization_id=:a"),
                         yctx).one() == (order, UUID(api["id"]))
        assert c.scalar(text("SELECT source_id FROM biz_order_lines WHERE id=:l"), {"l": line}) == UUID(api["id"])
        states = dict(c.execute(text("""SELECT id, status FROM data_sources WHERE id = ANY(:ids)"""),
                                {"ids": [old_orders, old_lines, other]}).all())
        assert states == {old_orders: "deleted", old_lines: "deleted", other: "paused"}
        assert c.scalar(text("SELECT secret_ciphertext FROM data_sources WHERE id=:s"), {"s": old_orders}) is None
        actions = c.execute(text("""SELECT action, metadata FROM audit_events WHERE organization_id=:a
          AND action IN ('source.promote', 'source.delete') ORDER BY action"""), yctx).all()
    assert [a for a, _ in actions] == ["source.delete", "source.delete", "source.promote"]
    assert actions[-1][1] == {"replaced": 2, "rows_moved": 2}
    assert runs(yctx, api["id"])[-1]["status"] == "queued"
    # The next read writes as primary and updates the same row in place (the app now says 500000, plus order 103).
    with yctx["admin"].begin() as c:
        c.execute(text("DELETE FROM sync_runs WHERE source_id=:s"), {"s": api["id"]})
    assert run(yctx, api, FakeApp(), keys) == {"succeeded": 1}
    with yctx["admin"].connect() as c:
        got = c.execute(text("SELECT id, external_id, total_minor FROM biz_orders WHERE source_id=:s ORDER BY 2"),
                        {"s": api["id"]}).all()
        lines = c.execute(text("SELECT id, external_id FROM biz_order_lines WHERE source_id=:s ORDER BY 2"),
                          {"s": api["id"]}).all()
    assert got[0] == (order, "101", 500000) and [g[1] for g in got] == ["101", "103"]
    assert lines[0] == (line, "101:1")
    # Promoted once only.
    assert yctx["client"].post(f"/org/data-sources/{api['id']}/promote").status_code == 409


def test_nc_124_02_refusals(yctx, keys):
    pg = pg_source(yctx, "customers")
    api = add(yctx, body("customers"))
    # Not verified yet (never read): refused, nothing changes.
    assert yctx["client"].post(f"/org/data-sources/{api['id']}/promote").status_code == 409
    verified(yctx, api)
    assert yctx["client"].post(f"/org/data-sources/{pg}/promote").status_code == 409
    primary = add(yctx, body("receipts", mode="primary"))
    verified(yctx, primary)
    assert yctx["client"].post(f"/org/data-sources/{primary['id']}/promote").status_code == 409
    assert yctx["client"].post(f"/org/data-sources/{uuid4()}/promote").status_code == 404
    # Only the owner, and only within the organization.
    assert sign_in(yctx, "viewer").post(f"/org/data-sources/{api['id']}/promote").status_code == 403
    yctx["client"] = sign_in(yctx)
    with yctx["admin"].begin() as c:
        c.execute(text("INSERT INTO memberships(id,organization_id,user_id,role,status) VALUES (:id,:b,:o,'owner','active')"),
                  {"id": uuid4(), "b": yctx["b"], "o": yctx["owner"]})
    foreign = pg_source(yctx, "customers", org=yctx["b"])
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM data_sources WHERE id=:s"), {"s": pg}) == "active"
    assert yctx["client"].post(f"/org/data-sources/{api['id']}/promote").status_code == 200
    with yctx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM data_sources WHERE id=:s"), {"s": foreign}) == "active"
        assert c.scalar(text("SELECT status FROM data_sources WHERE id=:s"), {"s": pg}) == "deleted"
    # The function is not callable outside a tenant.
    with yctx["admin"].begin() as c, pytest.raises(Exception, match="no organization"):
        c.execute(text("SET LOCAL ROLE one_app"))
        c.execute(text("SELECT promote_app_source(:s)"), {"s": api["id"]})


def test_nc_124_03_reader_stops_on_a_cursor_that_does_not_move():
    def looping(request):
        return httpx.Response(200, json={"items": [], "next_cursor": "same"})

    def repeating(request):
        return httpx.Response(200, json={"items": [{"external_id": "1"}], "next_cursor": "same"})

    for handler in (looping, repeating):
        with httpx.Client(transport=httpx.MockTransport(handler)) as client, pytest.raises(thanhduc_api.AppApiError):
            thanhduc_api.Reader(client, HOST, "172.30.0.5", PORT, KEY).all("/one/v1/orders")

