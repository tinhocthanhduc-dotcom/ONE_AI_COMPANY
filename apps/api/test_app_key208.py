"""ONE-208: one new app key for every source on the same gate; refused keys counted apart from late sources."""
# ruff: noqa: F811
from uuid import uuid4

import secret_box
from sqlalchemy import text
from test_auth import context, sign_in  # noqa: F401
from test_sync import runs, sync_engine, yctx  # noqa: F401
from test_thanhduc_api123 import HOST, KEY, PORT, FakeApp, actx, add, body, keys, run  # noqa: F401

NEW = "tdai_" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6"
GATE = {"host": HOST, "port": PORT, "secret": NEW}


def sealed(ctx, source_id):
    with ctx["admin"].connect() as c:
        return c.scalar(text("SELECT secret_ciphertext FROM data_sources WHERE id=:s"), {"s": source_id})


def opened(ctx, source_id, private):
    with ctx["admin"].connect() as c:
        row = c.execute(text("SELECT organization_id, secret_ciphertext, secret_key_id FROM data_sources WHERE id=:s"),
                        {"s": source_id}).one()
    return secret_box.open_sealed(private, row[1], row[0], source_id, row[2])


def data(ctx):
    r = ctx["client"].get("/org/business-metrics", params={"from": "2026-12-01", "to": "2026-12-31"})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_nc_208_01_one_key_for_every_source_of_the_gate(actx, keys):
    mine = [add(actx, body(e, mode="primary")) for e in ("products", "customers", "receipts")]
    other = add(actx, body("quotes", config={"host": "other-app", "port": PORT, "mode": "primary"}))
    r = actx["client"].post("/org/data-sources/app-key", json=GATE)
    assert (r.status_code, r.json()) == (200, {"sources": 3, "queued": 3})
    assert NEW not in r.text
    for s in mine:
        assert opened(actx, s["id"], keys) == NEW
        assert [(x["status"], x["trigger"]) for x in runs(actx, s["id"])] == [("queued", "manual")]
    assert opened(actx, other["id"], keys) == KEY and runs(actx, other["id"]) == []
    with actx["admin"].connect() as c:
        logged = c.execute(text("""SELECT target_id, metadata::text FROM audit_events WHERE organization_id=:a
          AND action='source.secret_set'"""), actx).all()
    assert {str(x[0]) for x in logged} == {s["id"] for s in mine} and all(NEW not in x[1] for x in logged)
    # Again while the runs are open: the key is stored, no second run.
    assert actx["client"].post("/org/data-sources/app-key", json=GATE).json() == {"sources": 3, "queued": 0}
    assert all(len(runs(actx, s["id"])) == 1 for s in mine)


def test_nc_208_02_refused_shape_gate_and_role(actx, keys, monkeypatch):
    src = add(actx, body("products", mode="primary"))
    before = sealed(actx, src["id"])
    post = lambda **x: actx["client"].post("/org/data-sources/app-key", json=GATE | x).status_code
    assert post(secret="role:password1") == 422 and post(port="8000") == 422 and post(extra=1) == 422
    assert post(host="other-app") == 404 and post(port=8001) == 404
    monkeypatch.delenv("ONE_SECRETS_PUBLIC_KEY")
    assert post() == 503
    monkeypatch.undo()
    actx["client"].post("/auth/logout")
    sign_in(actx, "viewer")
    assert post() == 403
    assert sealed(actx, src["id"]) == before and runs(actx, src["id"]) == []


def test_nc_208_03_limits_of_sync_now_and_paused_sources_hold(actx, keys):
    busy, paused = add(actx, body("products", mode="primary")), add(actx, body("customers", mode="primary"))
    with actx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET status='paused' WHERE id=:s"), {"s": paused["id"]})
        for _ in range(6):
            c.execute(text("""INSERT INTO sync_runs(id,organization_id,source_id,trigger,requested_by,status,finished_at)
              VALUES (:id,:a,:s,'manual',:o,'failed',now())"""),
                      {"id": uuid4(), "a": actx["a"], "s": busy["id"], "o": actx["owner"]})
    assert actx["client"].post("/org/data-sources/app-key", json=GATE).json() == {"sources": 2, "queued": 0}
    assert opened(actx, busy["id"], keys) == NEW and opened(actx, paused["id"], keys) == NEW


def test_nc_208_04_other_organization_is_not_touched(actx, keys):
    theirs, mine = add(actx, body("products", mode="primary")), add(actx, body("customers", mode="primary"))
    before = sealed(actx, theirs["id"])
    with actx["admin"].begin() as c:
        c.execute(text("""INSERT INTO memberships(id,organization_id,user_id,role,status)
          VALUES (:id,:b,:owner,'viewer','suspended')"""), {"id": uuid4(), "b": actx["b"], "owner": actx["owner"]})
        c.execute(text("UPDATE data_sources SET organization_id=:b WHERE id=:s"), {"b": actx["b"], "s": theirs["id"]})
    assert actx["client"].post("/org/data-sources/app-key", json=GATE).json() == {"sources": 1, "queued": 1}
    assert opened(actx, mine["id"], keys) == NEW
    assert sealed(actx, theirs["id"]) == before and runs(actx, theirs["id"]) == []


def test_nc_208_05_refused_key_is_counted_apart_until_a_good_read(actx, keys):
    src = add(actx, body("products", mode="primary"))
    assert run(actx, src, None, keys) == {"succeeded": 1}
    assert (data(actx)["sources_key_rejected"], data(actx)["sources_stale"]) == (0, 0)
    actx["client"].post("/org/data-sources/app-key", json=GATE)  # the fake app knows KEY only: NEW is refused
    with actx["admin"].begin() as c:
        c.execute(text("UPDATE data_sources SET last_synced_at = now() - interval '3 hours' WHERE id=:s"), {"s": src["id"]})
    from sync import process_due
    assert process_due(actx["sync"], uuid4(), {"thanhduc_api": FakeApp().connector()}, keys) == {"failed": 1}
    d = data(actx)
    # Still 'active' and still stale for the agents; the web names the cause and does not count it twice.
    assert (d["sources_failed"], d["sources_stale"], d["sources_key_rejected"], d["sources_stale_other"]) == (0, 1, 1, 0)
    assert actx["client"].post("/org/data-sources/app-key", json=GATE | {"secret": KEY}).json()["queued"] == 1
    assert process_due(actx["sync"], uuid4(), {"thanhduc_api": FakeApp().connector()}, keys) == {"succeeded": 1}
    d = data(actx)
    assert (d["sources_stale"], d["sources_key_rejected"], d["sources_stale_other"]) == (0, 0, 0)
