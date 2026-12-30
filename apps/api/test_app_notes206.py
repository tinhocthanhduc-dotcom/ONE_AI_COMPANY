"""ONE-206 (ADR-0009 chỗ 6): the app analyst's weekly note comes to ONE and shows in the morning brief."""
# ruff: noqa: F811
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import app_notes
import briefing
import pytest
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_app_briefs121 import as_app, connect, ctx  # noqa: F401
from test_auth import context, sign_in  # noqa: F401
from test_biz_metrics import mctx  # noqa: F401

VN = ZoneInfo("Asia/Ho_Chi_Minh")
NOTE = "Tuần qua khách hỏi Facebook tăng 20%, Zalo OA giảm. Anh nên đăng thêm bài mực HP, gọi 0912345678 để hỏi."


def today():
    return datetime.now(VN).date()


def monday(weeks_ago=0):
    d = today()
    return d - timedelta(days=d.weekday() + 7 * weeks_ago)


@pytest.fixture
def nctx(ctx):
    yield ctx
    with ctx["admin"].begin() as c:
        c.execute(text("DELETE FROM app_notes WHERE organization_id IN (:a, :b)"), ctx)
        c.execute(text("DELETE FROM audit_events WHERE organization_id IN (:a, :b) AND action = 'app.note'"), ctx)


def send(c, key, **over):
    body = {"kind": "week", "period": monday(1).isoformat(), "text": NOTE} | over
    return c["client"].post("/ext/v1/notes", json=body, headers=as_app(c, key))


def test_nc_206_01_app_sends_week_note_masked_and_replaces(nctx):
    made = connect(nctx, scopes=["results.write"])
    r = send(nctx, made["key"])
    assert r.status_code == 200 and r.json()["created"] is True
    assert send(nctx, made["key"], text=NOTE + " Thêm một câu.").json()["created"] is False
    with nctx["admin"].connect() as c:
        rows = c.execute(text("SELECT period, text FROM app_notes WHERE organization_id=:a"), nctx).all()
        audits = c.execute(text("SELECT metadata FROM audit_events WHERE organization_id=:a AND action='app.note'"),
                           nctx).scalars().all()
    assert len(rows) == 1 and rows[0][0] == monday(1)
    assert "0912345678" not in rows[0][1] and rows[0][1].endswith("Thêm một câu.")
    assert len(audits) == 2 and audits[0]["masked_values"] >= 1


def test_nc_206_02_refusals(nctx):
    made = connect(nctx, scopes=["results.write"])
    assert send(nctx, made["key"], period=(monday(1) + timedelta(days=1)).isoformat()).status_code == 422  # not Monday
    assert send(nctx, made["key"], period=monday(3).isoformat()).status_code == 422  # too old
    assert send(nctx, made["key"], period=(monday() + timedelta(days=7)).isoformat()).status_code == 422  # future
    assert send(nctx, made["key"], text="ngắn").status_code == 422
    assert send(nctx, made["key"], kind="month").status_code == 422
    assert send(nctx, made["key"], extra=1).status_code == 422
    other = connect(nctx, scopes=["briefs.read"], name="App khác")
    assert send(nctx, other["key"]).status_code == 401  # key without results.write


def test_nc_206_03_morning_brief_shows_latest_note_per_active_app(nctx):
    made = connect(nctx, scopes=["results.write"])
    # The newer week is sent first: "newest" means the newest week, not the last one received.
    assert send(nctx, made["key"], period=monday().isoformat()).status_code == 200
    assert send(nctx, made["key"], text="Ghi chú tuần cũ hơn, chỉ ghi chú mới nhất hiện ra.").status_code == 200
    with tenant_transaction(engine(), TenantContext(nctx["a"])) as c:
        doc = briefing.morning(c, nctx["a"], today())
    assert [n["period"] for n in doc["app_notes"]] == [monday().isoformat()]
    assert doc["app_notes"][0]["app"] == "App marketing"
    line = briefing.zalo_text(doc | {"day": today().isoformat()})
    assert "Nhận xét tuần (App marketing): Tuần qua khách hỏi Facebook tăng 20%" in line
    assert app_notes.lines([{"app": "A", "text": "x" * 400}])[0].endswith("…")
    with nctx["admin"].begin() as c:
        c.execute(text("UPDATE connected_apps SET status='revoked', revoked_at=now(), version = version + 1 WHERE id=:i"), {"i": made["id"]})
    with tenant_transaction(engine(), TenantContext(nctx["a"])) as c:
        assert app_notes.latest(c, today()) == []


def test_nc_206_05_note_of_last_week_shows_for_8_days_after_it_came(nctx):
    """The app sends last week's note (period = the Monday before); it must not vanish from Wednesday on."""
    made = connect(nctx, scopes=["results.write"])
    assert send(nctx, made["key"]).status_code == 200  # period = monday(1), as the app sends it
    with tenant_transaction(engine(), TenantContext(nctx["a"])) as c:
        for later in range(app_notes.SHOW_DAYS + 1):
            shown = app_notes.latest(c, today() + timedelta(days=later))
            assert [n["period"] for n in shown] == [monday(1).isoformat()], later
        assert app_notes.latest(c, today() + timedelta(days=app_notes.SHOW_DAYS + 1)) == []
        assert app_notes.latest(c, today() - timedelta(days=1)) == []  # not before it came


def test_nc_206_04_downgrade_refuses_with_notes(nctx):
    import os
    import subprocess
    made = connect(nctx, scopes=["results.write"])
    assert send(nctx, made["key"]).status_code == 200
    result = subprocess.run(["alembic", "downgrade", "117_app_pl_months"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "would be lost" in result.stderr
    with nctx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "136_more_process_switches"
