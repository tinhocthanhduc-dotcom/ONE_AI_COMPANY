"""ONE-028: one output correction per step, budget-guarded, audited as codes; SDK clients closed."""
import asyncio
import json

import agent_output
import finance_agent
import model_catalog
import test_budget
import test_finance_agent as tf
import test_worker_model
from model_gateway import FakeProviderModel
from sqlalchemy import text

budget_context = test_budget.budget_context
context = test_budget.context
model_ctx = test_worker_model.model_ctx
fctx = tf.fctx

DIGITS = "Chi phí là 123456 đồng."


def scripted(monkeypatch, *responses):
    models = []

    def factory(**default):
        model = FakeProviderModel(**(default | {"response": [json.dumps(r, ensure_ascii=False) for r in responses]}))
        models.append(model)
        return model

    monkeypatch.setattr(finance_agent, "FakeProviderModel", factory)
    return models


def bad_report():
    report = json.loads(json.dumps(tf.VALID))
    report["summary"] = DIGITS
    report["observations"][0]["metric"] = "total.not_a_metric"
    return report


def spent(ctx):
    with ctx["admin"].connect() as c:
        return c.scalar(text("SELECT spent_minor FROM budget_accounts WHERE id=:id"), {"id": ctx["accounts"]["agent"]})


def rejections(ctx):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT metadata FROM audit_events WHERE organization_id=:a AND action='agent.output_rejected'"),
                         ctx).scalars().all()


def test_nc_028_01_one_correction_produces_a_report(fctx, monkeypatch):
    ctx = fctx
    before = spent(ctx)
    models = scripted(monkeypatch, bad_report(), tf.VALID)
    run, error = tf.run_worker(ctx)
    assert error is None and tf.run_status(ctx, run).status == "done"
    [row] = tf.reports(ctx)
    assert models[0].calls == 2
    # Both calls are charged, each reserved through the gateway; the stored report is the corrected one.
    assert row["actual_minor"] == 80 and spent(ctx) - before == 80
    assert row["report"]["summary"] == tf.VALID["summary"]
    assert rejections(ctx) == []


def test_nc_028_02_second_failure_stops_and_audits_codes_only(fctx, monkeypatch):
    ctx = fctx
    models = scripted(monkeypatch, bad_report(), bad_report(), tf.VALID)
    run, error = tf.run_worker(ctx)
    assert isinstance(error, agent_output.OutputRejected)
    assert models[0].calls == agent_output.OUTPUT_RETRIES + 1 == 2
    assert tf.reports(ctx) == [] and tf.run_status(ctx, run).status == "failed"
    [meta] = rejections(ctx)
    assert meta["step"] == finance_agent.STEP and meta["max_attempts"] == 2
    assert meta["reasons"] == [{"type": "value_error", "loc": "summary"}] * 2
    assert {"type": "value_error", "loc": "summary"} in meta["reasons"]
    dumped = json.dumps(meta, ensure_ascii=False)
    assert "123456" not in dumped and "not_a_metric" not in dumped and "Chi phí" not in dumped


def test_nc_028_03_correction_needs_its_own_reservation(fctx, monkeypatch):
    ctx = fctx
    with ctx["admin"].begin() as c:
        # Enough for the first worst-case reservation (2000) but not for a second one.
        c.execute(text("UPDATE budget_accounts SET limit_minor=spent_minor+reserved_minor+2030 WHERE id=:id"),
                  {"id": ctx["accounts"]["agent"]})
        limit = c.scalar(text("SELECT limit_minor FROM budget_accounts WHERE id=:id"), {"id": ctx["accounts"]["agent"]})
    models = scripted(monkeypatch, bad_report(), tf.VALID)
    _run, error = tf.run_worker(ctx)
    assert error is not None and models[0].calls == 1 and tf.reports(ctx) == []
    assert spent(ctx) <= limit


def test_nc_028_04_untrusted_field_names_are_not_audited():
    from pydantic_ai.messages import ModelRequest, ToolReturnPart
    part = ToolReturnPart(tool_name="final_result", tool_call_id="a", outcome="retried",
                          content=[{"type": "extra_forbidden", "loc": ("observations", 0, "gọi 0909 123 456"),
                                    "msg": "Extra inputs are not permitted", "input": "0909 123 456"}])
    text_part = ToolReturnPart(tool_name="send_0909123456", tool_call_id="b", outcome="retried",
                               content="Unknown tool name: 'send_0909123456'")
    ok_part = ToolReturnPart(tool_name="final_result", tool_call_id="c", content="Final result processed.")
    allowed = agent_output.schema_fields(finance_agent.FinanceReport)
    reasons = agent_output.rejection_reasons([ModelRequest(parts=[part, text_part, ok_part])], allowed=allowed)
    assert reasons == [{"type": "extra_forbidden", "loc": "observations.0.?"}, {"type": "check_failed", "loc": ""}]
    assert "0909" not in json.dumps(reasons)


def test_nc_028_05_owned_sdk_client_is_closed_in_its_loop():
    owned = model_catalog.build_adapter("anthropic:claude-haiku-5-5", env=tf_env())
    sdk = owned._sdk
    assert sdk is not None and not sdk.is_closed()
    asyncio.run(agent_output.close_adapter(owned))
    assert sdk.is_closed() and owned._sdk is None
    # A caller-supplied client belongs to the caller and is left open.
    import httpx2
    shared = httpx2.AsyncClient()
    borrowed = model_catalog.build_adapter("openai:gpt-6-luna", env=tf_env(), http_client=shared)
    assert borrowed._sdk is None
    asyncio.run(agent_output.close_adapter(borrowed))
    assert not shared.is_closed
    asyncio.run(shared.aclose())


def test_nc_028_06_adapter_closed_even_when_the_run_fails(fctx, monkeypatch):
    ctx = fctx
    closed = []

    async def aclose(self):
        closed.append(True)

    monkeypatch.setattr(FakeProviderModel, "aclose", aclose, raising=False)
    scripted(monkeypatch, bad_report())
    _run, error = tf.run_worker(ctx)
    assert isinstance(error, agent_output.OutputRejected) and closed == [True]


def tf_env():
    return {"ONE_REAL_MODELS": "1", "ANTHROPIC_API_KEY": "sk-ant-test", "OPENAI_API_KEY": "sk-openai-test"}


def test_nc_028_07_business_check_failure_gets_one_correction(fctx, monkeypatch):
    ctx = fctx
    unknown = json.loads(json.dumps(tf.VALID))
    unknown["observations"][0]["metric"] = "total.not_a_metric"
    models = scripted(monkeypatch, unknown, unknown)
    _run, error = tf.run_worker(ctx)
    assert isinstance(error, agent_output.OutputRejected) and "unknown metric" in str(error)
    assert models[0].calls == 2 and tf.reports(ctx) == []
    [meta] = rejections(ctx)
    assert meta["reasons"] == [{"type": "check_failed", "loc": ""}] * 2


def test_nc_028_08_only_schema_field_names_reach_audit(fctx, monkeypatch):
    ctx = fctx
    allowed = agent_output.schema_fields(finance_agent.FinanceReport)
    assert {"summary", "observations", "metric", "comment", "confidence"} <= allowed and "nguyen_van_a" not in allowed
    invented = json.loads(json.dumps(tf.VALID))
    invented["nguyen_van_a"] = "khach hang"
    invented["observations"][0]["tran_thi_b"] = "x"
    models = scripted(monkeypatch, invented, invented)
    _run, error = tf.run_worker(ctx)
    assert isinstance(error, agent_output.OutputRejected) and models[0].calls == 2
    [meta] = rejections(ctx)
    dumped = json.dumps(meta)
    assert "nguyen_van_a" not in dumped and "tran_thi_b" not in dumped and "khach" not in dumped
    assert {"type": "extra_forbidden", "loc": "?"} in meta["reasons"]
    assert {"type": "extra_forbidden", "loc": "observations.0.?"} in meta["reasons"]
    # An extra key that happens to equal a schema name is still hidden; missing schema fields stay readable.
    from pydantic_ai.messages import ModelRequest, ToolReturnPart
    part = ToolReturnPart(tool_name="final_result", tool_call_id="a", outcome="retried",
                          content=[{"type": "extra_forbidden", "loc": ("observations", 0, "summary")},
                                   {"type": "missing", "loc": ("summary",)},
                                   {"type": "string_type", "loc": ("nguyen_van_a", "le_van_c")}])
    assert agent_output.rejection_reasons([ModelRequest(parts=[part])], allowed=allowed) == [
        {"type": "extra_forbidden", "loc": "observations.0.?"}, {"type": "missing", "loc": "summary"},
        {"type": "string_type", "loc": "?.?"}]


def test_nc_029_01_request_prefix_is_stable_across_the_correction():
    """ONE-029: the correction request must extend the first one byte for byte (system, tools,
    earlier messages), or Anthropic rejects the replayed thinking block and the cache is lost."""
    import httpx2
    from pydantic_ai import Agent

    bad = json.loads(json.dumps(tf.VALID))
    bad["summary"] = DIGITS
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        report = bad if len(bodies) == 1 else tf.VALID
        return httpx2.Response(200, json={
            "id": f"msg_{len(bodies)}", "type": "message", "role": "assistant", "model": body["model"],
            "stop_reason": "end_turn", "stop_sequence": None,
            "content": [{"type": "thinking", "thinking": "", "signature": "sig"},
                        {"type": "text", "text": json.dumps(report, ensure_ascii=False)}],
            "usage": {"input_tokens": 100, "output_tokens": 50}})

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    adapter = model_catalog.build_adapter("anthropic:claude-haiku-5-5", env=tf_env(), http_client=client)
    agent = Agent(output_type=finance_agent.FinanceReport, instructions=finance_agent.INSTRUCTIONS, retries=1)
    result = asyncio.run(agent.run("facts", model=adapter))
    assert result.output.summary == tf.VALID["summary"] and len(bodies) == 2
    first, second = bodies
    assert {k: v for k, v in first.items() if k != "messages"} == {k: v for k, v in second.items() if k != "messages"}
    assert second["messages"][:len(first["messages"])] == first["messages"]
    asyncio.run(client.aclose())


def test_nc_029_02_reservation_covers_the_framing_announcement():
    from pydantic_ai._framing import lookalike_note_announcement
    longest = max(len(lookalike_note_announcement(system_role=r, sealed=s).encode())
                  for r in (True, False) for s in (True, False))
    assert model_catalog.FRAMING_ANNOUNCEMENT_TOKENS >= longest
    assert model_catalog.STABLE_PREFIX == {"framing_announcement": "always"}
