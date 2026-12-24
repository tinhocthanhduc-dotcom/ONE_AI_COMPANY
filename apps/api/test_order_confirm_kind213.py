"""ONE-213: the order-confirmation kind (ONE-164) is accepted by the database, not only by the code (synthetic data only)."""
# ruff: noqa: F811
import os
import subprocess

from test_agent_staff139 import actx, seed  # noqa: F401  (fixture)
from test_app_outbox153 import connect, ready
from test_auth import context, sign_in  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)
from test_send_switches161 import ext, now_iso, sctx, switch  # noqa: F401  (fixture)


def test_nc_213_01_sent_log_stores_order_confirmation_with_other_kinds(sctx):
    app = connect(sctx, scopes=("sends.log", "messages.send"))
    ready(sctx)
    items = [{"id": "zns-51", "kind": "zns_order_confirm", "channel": "zns", "status": "sent", "customer_code": "KTD042",
              "at": now_iso()},
             {"id": "zns-57", "kind": "zns_followup", "channel": "zns", "status": "sent", "customer_code": "KTD042",
              "at": now_iso()}]
    r = ext(sctx, app["key"], "post", "/ext/v1/sent-log", json={"items": items})
    assert r.status_code == 200 and r.json() == {"stored": 2, "repeated": 0}
    kinds = {row["kind"] for row in sign_in(sctx).get("/org/sent-today").json()["rows"]}
    assert {"zns_order_confirm", "zns_followup"} <= kinds


def test_nc_213_02_owner_switches_order_confirmation_and_app_sees_it(sctx):
    app = connect(sctx, scopes=("sends.log",))
    assert switch(sctx, "zns_order_confirm", False).status_code == 200
    assert ext(sctx, app["key"]).json()["switches"]["zns_order_confirm"] is False
    assert switch(sctx, "zns_order_confirm", True).status_code == 200
    assert ext(sctx, app["key"]).json()["switches"]["zns_order_confirm"] is True


def test_nc_213_03_downgrade_refuses_to_drop_order_confirmation_rows(sctx):
    assert switch(sctx, "zns_order_confirm", False).status_code == 200
    result = subprocess.run(["alembic", "downgrade", "120_agent_work"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "zns_order_confirm rows exist" in (result.stdout + result.stderr)


def test_nc_213_04_web_lists_every_switch_kind():
    import re

    import send_switches
    web = os.path.join(os.path.dirname(__file__), "..", "web", "app", "lib", "sendswitches.mjs")
    with open(web, encoding="utf-8") as f:
        block = re.search(r"export const KINDS = \[(.*?)\];", f.read(), re.DOTALL).group(1)
    listed = set(re.findall(r'"([a-z_]+)"', block))
    assert listed == set(send_switches.KINDS)
