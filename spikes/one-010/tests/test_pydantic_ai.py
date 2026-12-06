"""Kiểm tra ứng viên Pydantic AI (fake model qua FunctionModel, ledger ONE ngoài framework)."""
import asyncio
import json
from uuid import uuid4

import pytest
from conftest import run_cli

import one_controls as one
import pa_research as pa
from fake_provider import FakeProvider


def _statuses(org):
    return [(c[0].split(":", 1)[1], c[1]) for c in one.LEDGER.calls(org)]


def _run(coro):
    return asyncio.run(coro)


def test_happy_path_with_approval_pause(org, run_id):
    p = FakeProvider({})
    r = _run(pa.start(p, org, run_id, 1))
    assert r.status == "waiting_approval"
    p2 = FakeProvider({})  # "khởi động lại": provider/agent mới, trạng thái lấy từ ONE
    r = _run(pa.approve(p2, org, run_id, 1))
    assert r.status == "done" and p2.calls == ["report"]
    assert _statuses(org) == [("a1:plan:0", "settled"), ("a1:report:0", "settled")]
    assert one.LEDGER.account(org)[1] == 0


def test_reject_stops_before_report(org, run_id):
    p = FakeProvider({})
    _run(pa.start(p, org, run_id, 1))
    r = _run(pa.approve(p, org, run_id, 1, approved=False))
    assert r.status == "rejected" and "report" not in p.calls


def test_structured_output_retry_reserves_each_request(org, run_id):
    p = FakeProvider({"plan": ["malformed", "ok"]})
    r = _run(pa.start(p, org, run_id, 1))
    assert r.status == "waiting_approval"
    # Lần retry do framework tự làm vẫn đi qua GuardedModel -> có reservation riêng.
    assert _statuses(org) == [("a1:plan:0", "settled"), ("a1:plan:1", "settled")]


def test_retry_cap(org, run_id):
    from pydantic_ai.exceptions import UnexpectedModelBehavior
    p = FakeProvider({"plan": ["malformed"]})
    with pytest.raises(UnexpectedModelBehavior):
        _run(pa.start(p, org, run_id, 1))
    assert len(one.LEDGER.calls(org)) == 2  # retries=1 -> tổng 2 request


def test_timeout_holds_reservation_and_does_not_retry(org, run_id):
    p = FakeProvider({"plan": ["slow"]}, slow_seconds=1.0)
    with pytest.raises(one.ModelTimeout):
        _run(pa.start(p, org, run_id, 1))
    assert _statuses(org) == [("a1:plan:0", "usage_unknown")]
    assert one.LEDGER.account(org)[1] == 2_000


def test_missing_usage_stops_run_even_though_function_model_would_estimate(org, run_id):
    p = FakeProvider({"plan": ["no_usage"]})
    with pytest.raises(one.UsageUnknown):
        _run(pa.start(p, org, run_id, 1))
    assert _statuses(org) == [("a1:plan:0", "usage_unknown")]


def test_budget_fail_closed_before_provider_call(run_id):
    poor = uuid4()
    one.open_account(poor, 1_000)
    p = FakeProvider({})
    with pytest.raises(one.BudgetExceeded):
        _run(pa.start(p, poor, run_id, 1))
    with pytest.raises(one.NoBudgetAccount):
        _run(pa.start(p, uuid4(), run_id, 1))
    assert p.calls == []


def test_prompt_injection_tool_call_is_deferred_not_executed(org, run_id):
    pa.SEND_EMAIL_EXECUTED.clear()
    p = FakeProvider({"report": ["inject"]})
    _run(pa.start(p, org, run_id, 1))
    r = _run(pa.approve(p, org, run_id, 1))
    assert r.status == "waiting_outbound_approval"
    assert pa.SEND_EMAIL_EXECUTED == []  # thân tool không chạy
    assert one.outbound(org, run_id) == [("send_email", "pending_approval")]


def test_crash_mid_report_then_resume_from_one_state(org, run_id):
    args = ["--org", str(org), "--run", run_id]
    r = run_cli("pa_research", *args, "--attempt", "1", "--action", "start")
    assert r.returncode == 0, r.stderr
    r = run_cli("pa_research", *args, "--attempt", "1", "--action", "approve",
                crash=f"{run_id}:a1:report:0")
    assert r.returncode == 99
    r = run_cli("pa_research", *args, "--attempt", "2", "--action", "approve")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["status"] == "done"
    assert _statuses(org) == [("a1:plan:0", "settled"), ("a1:report:0", "reserved"),
                              ("a2:report:0", "settled")]
