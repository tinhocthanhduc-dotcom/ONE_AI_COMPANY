"""ONE-242: website requests the sales app answers itself do not open a second answering case (synthetic data)."""
# ruff: noqa: F811
from datetime import timedelta

import app_inquiries
import main
import pytest
from sqlalchemy import text
from test_app_inquiries127 import connect as connect_app
from test_app_inquiries127 import send
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401
from test_inquiries098 import sales_staff
from test_web_form118 import NOW, Site, connect, item, rows, run, status, wf  # noqa: F401


@pytest.fixture
def both(wf):
    for key in [k for k in main._buckets if k and str(k[0]) == "app-inquiries-ip"]:
        main._buckets.pop(key, None)
    sales_staff(wf)
    connect(wf)
    made = connect_app(wf)
    yield wf | {"key": made["key"], "app": made["id"]}
    with wf["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("app_inquiries", "connected_apps", "staff_profiles"):
            c.execute(text(f"DELETE FROM {table} WHERE organization_id IN (:a, :b)"), wf)
        c.execute(text("""DELETE FROM audit_events WHERE organization_id IN (:a, :b)
          AND (action LIKE 'connected_app.%' OR action LIKE 'app_inquiries.%')"""), wf)


def web(n, minutes_ago=2, **values):
    return {"id": f"q-{n}", "source": "website", "received_at": (NOW - timedelta(minutes=minutes_ago)).isoformat()} | values


def age(ctx, n, minutes):
    with ctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""UPDATE inquiries SET stage_at = stage_at - make_interval(mins => :m)
          WHERE organization_id = :a AND ext_ref = :ref"""), ctx | {"m": minutes, "ref": f"web:q-{n}"})


def test_nc_242_01_app_ties_and_replies_never_creates(both):
    r = send(both, both["key"], [web(1)])
    assert r.json() == {"created": 0, "replied": 0, "known": 0, "skipped": {"source": 1}, "website": []}
    assert run(both, Site([item(1)])) == 1
    r = send(both, both["key"], [web(1), web(9)])
    assert r.json() == {"created": 0, "replied": 0, "known": 1, "skipped": {"source": 1}, "website": ["q-1"]}
    replied = (NOW + timedelta(minutes=1)).isoformat()
    r = send(both, both["key"], [web(1, replied_at=replied)])
    assert r.json()["replied"] == 1 and r.json()["website"] == ["q-1"]
    [row] = rows(both)
    assert row["stage"] == "replied" and row["first_reply_at"] is not None and row["source"] == "website"
    assert "website" not in send(both, both["key"], []).json()


def test_nc_242_02_claimed_form_records_without_second_case(both):
    run(both, Site([item(1)]))
    assert rows(both)[0]["assignee_id"] is not None          # nobody claimed yet: as before
    send(both, both["key"], [web(1)])
    assert run(both, Site([item(1), item(2)])) == 1
    second = rows(both)[1]
    assert second["ext_ref"] == "web:q-2" and second["phone"] == "0912345678" and second["step_due_at"] is None
    r = send(both, both["key"], [web(2, replied_at=(NOW + timedelta(minutes=1)).isoformat())])
    assert r.json()["replied"] == 1 and rows(both)[1]["stage"] == "replied"
    age(both, 2, 30)
    run(both, Site([]))
    assert rows(both)[1]["step_due_at"] is None


def test_nc_242_03_app_silent_case_opens_after_ten_minutes_even_if_feed_fails(both):
    run(both, Site([item(1)]))
    send(both, both["key"], [web(1)])
    run(both, Site([item(2), item(3)]))
    run(both, Site([]))
    assert [r["step_due_at"] is None for r in rows(both)] == [False, True, True]
    age(both, 2, 11)
    assert run(both, Site(status=500)) == 0 and status(both)["error_code"] == "http_error"
    by = {r["ext_ref"]: r for r in rows(both)}
    assert by["web:q-2"]["step_due_at"] is not None and by["web:q-2"]["assignee_id"] is not None
    assert by["web:q-3"]["step_due_at"] is None
    run(both, Site([]))
    assert len(rows(both)) == 3                               # one case only


def test_nc_242_04_revoked_app_no_longer_claims(both):
    run(both, Site([item(1)]))
    send(both, both["key"], [web(1)])
    assert sign_in(both).post(f"/org/apps/{both['app']}/revoke").status_code in (200, 204)
    run(both, Site([item(2)]))
    assert rows(both)[1]["step_due_at"] is not None


def test_nc_242_05_website_ties_do_not_use_the_hourly_cap(both, monkeypatch):
    monkeypatch.setattr(app_inquiries, "MAX_PER_HOUR", 1)
    run(both, Site([item(1), item(2)]))
    send(both, both["key"], [web(1), web(2)])
    r = send(both, both["key"], [{"id": "z1", "source": "zalo", "received_at": NOW.isoformat()}])
    assert r.json()["created"] == 1
