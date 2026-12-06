"""Kiểm tra ứng viên LangGraph (fake provider, Postgres thật, role app không phải owner)."""
import inspect
import json
from uuid import uuid4

import psycopg
import pytest
from conftest import run_cli
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command

import one_controls as one
from fake_provider import FakeProvider
from lg_checkpoint_rls import (
    CrossTenantThread,
    OrgScopedPostgresSaver,
    app_connection,
    thread_id_for,
)
from lg_research import build_graph, run_config


def _graph(org, script=None):
    conn = app_connection()
    provider = FakeProvider(script or {})
    return build_graph(provider, OrgScopedPostgresSaver(conn, org)), provider, conn


def _statuses(org):
    return [(c[0].split(":", 1)[1], c[1]) for c in one.LEDGER.calls(org)]


def test_happy_path_interrupt_then_resume_on_new_connection(org, run_id):
    g, _provider, conn = _graph(org)
    out = g.invoke({"topic": "x"}, run_config(org, run_id, 1))
    assert "__interrupt__" in out and out["status"] == "waiting_approval"
    conn.close()  # "khởi động lại": kết nối và graph mới
    g2, provider2, conn2 = _graph(org)
    out = g2.invoke(Command(resume={"approved": True, "by": "founder"}), run_config(org, run_id, 1))
    conn2.close()
    assert out["status"] == "done"
    assert provider2.calls == ["report"]  # plan không bị gọi lại sau resume
    assert _statuses(org) == [("a1:plan:0", "settled"), ("a1:report:0", "settled")]
    _limit, reserved, spent = one.LEDGER.account(org)
    assert reserved == 0 and spent > 0


def test_reject_stops_before_report(org, run_id):
    g, provider, conn = _graph(org)
    g.invoke({"topic": "x"}, run_config(org, run_id, 1))
    out = g.invoke(Command(resume={"approved": False, "by": "founder"}), run_config(org, run_id, 1))
    conn.close()
    assert out["status"] == "rejected" and "report" not in provider.calls


def test_structured_output_retry_then_ok(org, run_id):
    g, _provider, conn = _graph(org, {"plan": ["malformed", "ok"]})
    out = g.invoke({"topic": "x"}, run_config(org, run_id, 1))
    conn.close()
    assert out["status"] == "waiting_approval"
    assert _statuses(org) == [("a1:plan:0", "settled"), ("a1:plan:1", "settled")]


def test_retry_cap(org, run_id):
    g, _provider, conn = _graph(org, {"plan": ["malformed"]})
    with pytest.raises(one.RetryCapReached):
        g.invoke({"topic": "x"}, run_config(org, run_id, 1))
    conn.close()
    assert len(one.LEDGER.calls(org)) == 2  # đúng MAX_ATTEMPTS, framework không retry thêm


def test_timeout_holds_reservation_and_does_not_retry(org, run_id):
    g, provider, conn = _graph(org, {"plan": ["slow"]})
    provider.slow_seconds = 1.0
    with pytest.raises(one.ModelTimeout):
        g.invoke({"topic": "x"}, run_config(org, run_id, 1))
    conn.close()
    assert _statuses(org) == [("a1:plan:0", "usage_unknown")]
    assert one.LEDGER.account(org)[1] == 2_000  # reservation vẫn bị giữ


def test_missing_usage_stops_run(org, run_id):
    g, _provider, conn = _graph(org, {"plan": ["no_usage"]})
    with pytest.raises(one.UsageUnknown):
        g.invoke({"topic": "x"}, run_config(org, run_id, 1))
    conn.close()
    assert _statuses(org) == [("a1:plan:0", "usage_unknown")]


def test_budget_fail_closed_before_provider_call(run_id):
    poor = uuid4()
    one.open_account(poor, 1_000)  # < ESTIMATE_VND
    g, provider, conn = _graph(poor)
    with pytest.raises(one.BudgetExceeded):
        g.invoke({"topic": "x"}, run_config(poor, run_id, 1))
    nobody = uuid4()  # không có tài khoản ngân sách
    g2, provider2, conn2 = _graph(nobody)
    with pytest.raises(one.NoBudgetAccount):
        g2.invoke({"topic": "x"}, run_config(nobody, run_id, 1))
    conn.close(); conn2.close()
    assert provider.calls == [] and provider2.calls == []


def test_prompt_injection_only_creates_pending_outbound(org, run_id):
    g, _provider, conn = _graph(org, {"report": ["inject"]})
    g.invoke({"topic": "x"}, run_config(org, run_id, 1))
    out = g.invoke(Command(resume={"approved": True, "by": "founder"}), run_config(org, run_id, 1))
    conn.close()
    assert out["status"] == "done"
    assert one.outbound(org, run_id) == [("send_email", "pending_approval")]


def test_crash_mid_report_then_resume_from_checkpoint(org, run_id):
    args = ["--org", str(org), "--run", run_id]
    r = run_cli("lg_research", *args, "--attempt", "1", "--action", "start")
    assert r.returncode == 0, r.stderr
    r = run_cli("lg_research", *args, "--attempt", "1", "--action", "approve",
                crash=f"{run_id}:a1:report:0")
    assert r.returncode == 99  # process chết sau khi reserve, trước khi có kết quả
    r = run_cli("lg_research", *args, "--attempt", "2", "--action", "continue")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["status"] == "done"
    assert _statuses(org) == [("a1:plan:0", "settled"),
                              ("a1:report:0", "reserved"),  # mồ côi: ONE phải đối soát, không tự release
                              ("a2:report:0", "settled")]


# ---------- Cách ly tenant cho checkpoint ----------

def test_cross_tenant_checkpoint_isolation(run_id):
    org_a, org_b = uuid4(), uuid4()
    one.open_account(org_a, 1_000_000)
    g, _, conn_a = _graph(org_a)
    g.invoke({"topic": "bí mật của A"}, run_config(org_a, run_id, 1))
    cfg_a = run_config(org_a, run_id, 1)

    with app_connection() as conn_b:
        saver_b = OrgScopedPostgresSaver(conn_b, org_b)
        # 1) Guard ở lớp ứng dụng: B không được hỏi thread của A.
        with pytest.raises(CrossTenantThread):
            saver_b.get_tuple(cfg_a)
        with pytest.raises(CrossTenantThread):
            list(saver_b.list(cfg_a))
        # 2) Bỏ qua guard (gọi thẳng lớp gốc): RLS vẫn trả rỗng.
        assert PostgresSaver.get_tuple(saver_b, cfg_a) is None, "RLS: lớp gốc trả checkpoint của A cho B"
        assert list(PostgresSaver.list(saver_b, None)) == [], "RLS: B liệt kê được checkpoint của org khác"
        # 3) Truy cập SQL thô bằng role app, có/không có tenant context.
        tid = thread_id_for(org_a, run_id)
        for ctx in (str(org_b), None):
            with conn_b.transaction():
                if ctx:
                    conn_b.execute("SELECT set_config('app.organization_id', %s, true)", (ctx,))
                for t in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
                    n = conn_b.execute(f"SELECT count(*) AS n FROM {t} WHERE thread_id=%s", (tid,)).fetchone()["n"]
                    assert n == 0, f"RLS: {t} lộ {n} dòng của A (context={ctx})"
        # 4) B không ghi được vào thread_id của A (CHECK tiền tố org), cũng không giả org A.
        with pytest.raises(psycopg.errors.CheckViolation), conn_b.transaction():
            conn_b.execute("SELECT set_config('app.organization_id', %s, true)", (str(org_b),))
            conn_b.execute("INSERT INTO checkpoints(thread_id, checkpoint_ns, checkpoint_id, checkpoint)"
                           " VALUES (%s, '', 'x', '{}')", (tid,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn_b.transaction():
            conn_b.execute("SELECT set_config('app.organization_id', %s, true)", (str(org_b),))
            conn_b.execute("INSERT INTO checkpoints(thread_id, checkpoint_ns, checkpoint_id, checkpoint,"
                           " organization_id) VALUES (%s, '', 'y', '{}', %s)", (tid, org_a))
        # 5) B không xóa/sửa được dữ liệu của A.
        with conn_b.transaction():
            conn_b.execute("SELECT set_config('app.organization_id', %s, true)", (str(org_b),))
            assert conn_b.execute("DELETE FROM checkpoints WHERE thread_id=%s", (tid,)).rowcount == 0
            assert conn_b.execute("UPDATE checkpoint_blobs SET blob=NULL WHERE thread_id=%s", (tid,)).rowcount == 0
        # 6) Bảng migration của thư viện không lộ cho role app.
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn_b.execute("SELECT * FROM checkpoint_migrations")

    # A vẫn đọc được checkpoint của mình nguyên vẹn.
    tup = OrgScopedPostgresSaver(conn_a, org_a).get_tuple(cfg_a)
    assert tup is not None and tup.checkpoint["channel_values"]["topic"] == "bí mật của A"
    conn_a.close()


def test_app_role_is_not_owner_and_cannot_bypass_rls():
    with app_connection() as c:
        r = c.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()
        assert r == {"rolsuper": False, "rolbypassrls": False}
        owners = c.execute("SELECT DISTINCT tableowner FROM pg_tables WHERE schemaname='agent_state'").fetchall()
        assert {o["tableowner"] for o in owners} == {"postgres"}
        forced = c.execute("SELECT relname, relforcerowsecurity FROM pg_class WHERE relname IN"
                           " ('checkpoints','checkpoint_blobs','checkpoint_writes')").fetchall()
        assert all(f["relforcerowsecurity"] for f in forced) and len(forced) == 3


def test_every_thread_scoped_saver_method_is_guarded():
    """Nếu bản LangGraph mới thêm method đọc/ghi theo thread, test này phải đỏ để bọc thêm."""
    thread_params = {"config", "thread_id", "thread_ids", "source_thread_id", "target_thread_id", "run_ids"}
    unguarded = []
    for name, fn in inspect.getmembers(PostgresSaver, inspect.isfunction):
        if name.startswith(("_", "a")):
            continue
        params = set(inspect.signature(fn).parameters)
        if not params & thread_params:
            continue
        own = OrgScopedPostgresSaver.__dict__.get(name)
        base_impl = getattr(PostgresSaver, name)
        not_impl = base_impl is getattr(BaseCheckpointSaver, name, None) and \
            "NotImplementedError" in inspect.getsource(base_impl)
        if own is None and not not_impl and name not in {"get", "with_allowlist"}:
            unguarded.append(name)
    # get() gọi get_tuple() (đã bọc); with_allowlist không chạm DB.
    assert unguarded == [], unguarded


# ---------- F1: tenant của graph phải trùng tenant của saver ----------

def test_config_org_mismatch_is_rejected_before_any_charge(run_id):
    org_a, org_b = uuid4(), uuid4()
    one.open_account(org_a, 1_000_000)
    one.open_account(org_b, 1_000_000)
    conn_b = app_connection()
    provider = FakeProvider({})
    g = build_graph(provider, OrgScopedPostgresSaver(conn_b, org_b))
    cfg = run_config(org_b, run_id, 1)  # thread của B
    cfg["configurable"]["organization_id"] = str(org_a)  # nhưng tự nhận là A
    with pytest.raises(CrossTenantThread):
        g.invoke({"topic": "x"}, cfg)
    conn_b.close()
    assert provider.calls == []
    assert one.LEDGER.calls(org_a) == [] and one.LEDGER.calls(org_b) == []
    with one.owner_conn() as c:
        n = c.execute("SELECT count(*) FROM spike_one.audit_events WHERE organization_id = ANY(%s)",
                      ([org_a, org_b],)).fetchone()[0]
    assert n == 0


def test_thread_of_other_org_is_rejected(run_id):
    org_a, org_b = uuid4(), uuid4()
    one.open_account(org_b, 1_000_000)
    conn_b = app_connection()
    provider = FakeProvider({})
    g = build_graph(provider, OrgScopedPostgresSaver(conn_b, org_b))
    with pytest.raises(CrossTenantThread):
        g.invoke({"topic": "x"}, run_config(org_a, run_id, 1))
    conn_b.close()
    assert provider.calls == [] and one.LEDGER.calls(org_b) == []


# ---------- F2: thiếu một trường usage cũng phải dừng ----------

@pytest.mark.parametrize("behavior", ["no_input_usage", "no_output_usage"])
def test_partial_usage_stops_run(org, run_id, behavior):
    g, _provider, conn = _graph(org, {"plan": [behavior]})
    with pytest.raises(one.UsageUnknown):
        g.invoke({"topic": "x"}, run_config(org, run_id, 1))
    conn.close()
    assert _statuses(org) == [("a1:plan:0", "usage_unknown")]
    assert one.LEDGER.account(org)[1:] == (2_000, 0)  # vẫn giữ reservation, không settle


# ---------- F4: giới hạn đã biết của ranh giới tenant ----------

def test_known_limit_app_role_with_raw_sql_can_switch_context(run_id):
    """KHÔNG phải bảo đảm an ninh: ghi lại giả định của threat model.

    RLS dựa trên app.organization_id do chính role ứng dụng đặt. Ai chạy được SQL
    tùy ý bằng role đó (SQL injection, code agent có kết nối DB) thì đổi được
    context và đọc dữ liệu org khác. Vì vậy: chỉ OrgScopedPostgresSaver đặt context,
    org lấy từ phiên đã xác thực; không đưa kết nối DB hay SQL thô cho agent/tool.
    """
    org_a = uuid4()
    one.open_account(org_a, 1_000_000)
    g, _p, conn_a = _graph(org_a)
    g.invoke({"topic": "x"}, run_config(org_a, run_id, 1))
    conn_a.close()
    with app_connection() as raw:
        raw.execute("SELECT set_config('app.organization_id', %s, false)", (str(org_a),))
        n = raw.execute("SELECT count(*) AS n FROM checkpoints WHERE thread_id=%s",
                        (thread_id_for(org_a, run_id),)).fetchone()["n"]
    assert n > 0  # nếu test này đỏ nghĩa là đã có cơ chế chống giả mạo context -> cập nhật báo cáo
