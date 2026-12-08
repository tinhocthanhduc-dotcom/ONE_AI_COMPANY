"""ONE-025 real-model adapters: catalog, owner-only choice, fail-closed worker and budget math.

Provider HTTP is served by an in-process httpx2.MockTransport; no request leaves the test.
"""
import asyncio
import json
import os
import subprocess
from uuid import uuid4

import httpx2
import model_catalog
import pytest
import research_agent
import test_budget
import test_research_agent
import test_worker_model
import worker
from main import engine
from model_gateway import (
    ClaimedRun,
    InputTooLarge,
    ModelGateway,
    RealProviderModel,
    estimate_input_tokens,
)
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tenant import TenantContext, tenant_transaction
from test_agents_api import set_role
from test_auth import sign_in

budget_context = test_budget.budget_context
context = test_budget.context
model_ctx = test_worker_model.model_ctx
rctx = test_research_agent.rctx
VALID = test_research_agent.VALID
HAIKU = "anthropic:claude-haiku-5-5"
LUNA = "openai:gpt-6-luna"
ENABLED = {"ONE_REAL_MODELS": "1", "ANTHROPIC_API_KEY": "sk-ant-test", "OPENAI_API_KEY": "sk-openai-test"}


class Provider:
    """Records requests and answers like the provider's API with the agent's output tool call."""

    def __init__(self, usage=(1200, 300), payload=VALID):
        self.requests, self.usage, self.payload = [], usage, payload

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append((request.url.host, request.url.path, request.headers, body))
        tin, tout = self.usage
        if request.url.host == "api.anthropic.com":
            if body.get("tools"):
                content = [{"type": "tool_use", "id": "toolu_1", "name": body["tools"][0]["name"], "input": self.payload}]
            else:
                content = [{"type": "text", "text": json.dumps(self.payload)}]
            return httpx2.Response(200, json={
                "id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "content": content,
                "stop_reason": "tool_use", "stop_sequence": None, "usage": {"input_tokens": tin, "output_tokens": tout}})
        if body.get("tools"):
            output = [{"type": "function_call", "id": "fc_1", "call_id": "call_1", "status": "completed",
                       "name": body["tools"][0]["name"], "arguments": json.dumps(self.payload)}]
        else:
            output = [{"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                       "content": [{"type": "output_text", "text": json.dumps(self.payload), "annotations": []}]}]
        return httpx2.Response(200, json={
            "id": "resp_1", "object": "response", "created_at": 0, "status": "completed", "model": body["model"],
            "output": output, "parallel_tool_calls": False, "tool_choice": "auto", "tools": [],
            "usage": {"input_tokens": tin, "output_tokens": tout, "total_tokens": tin + tout,
                      "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}})


def client(provider):
    return httpx2.AsyncClient(transport=httpx2.MockTransport(provider))


def set_model(ctx, key):
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE agents SET model_key=:key WHERE id=:id"), {"key": key, "id": ctx["agent"]})


def run_handler(ctx, env, provider):
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        run = worker.claim(c, uuid4(), lease_seconds=30, run_timeout=60, agent_only=True)
    try:
        worker.model_fake_handler(engine(), run, env=env, http_client=client(provider))
    except Exception as exc:  # noqa: BLE001
        with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
            worker.fail(c, run["id"], run["worker_id"])
        return run, exc
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        worker.complete(c, run["id"], run["worker_id"])
    return run, None


def ledger(ctx, run):
    with ctx["admin"].connect() as c:
        return c.execute(text("SELECT provider,model,kind,amount_minor,tokens_in,tokens_out FROM usage_ledger "
                              "WHERE task_run_id=:id ORDER BY created_at, kind"), {"id": run["id"]}).mappings().all()


# --- catalog and adapter construction -------------------------------------------------

def test_catalog_prices_round_up_and_overcount():
    haiku = model_catalog.CATALOG[HAIKU]
    # 1000 in * 10 + 500 out * 50 = 35_000 cents per MTok-unit -> 9.45 đồng -> 10
    assert haiku.cost_minor(1000, 500) == 10
    assert haiku.cost_minor(1, 1) == 1  # never free
    sonnet = model_catalog.CATALOG["anthropic:claude-sonnet-5-5"]
    assert sonnet.cost_minor(1_000_000, 0) == 54_000  # $2 at 27,000 đ/USD
    assert set(model_catalog.MODEL_KEYS) == {"fake", *model_catalog.CATALOG}
    assert all("api" not in json.dumps(row).lower() for row in model_catalog.public_catalog())


@pytest.mark.parametrize("case, key, env", [
    ("nc_025_01_unknown_model", "anthropic:claude-opus-5-5", ENABLED),
    ("nc_025_01_switched_off", HAIKU, {**ENABLED, "ONE_REAL_MODELS": "0"}),
    ("nc_025_01_switch_missing", HAIKU, {"ANTHROPIC_API_KEY": "sk-ant-test"}),
    ("nc_025_01_no_key", LUNA, {"ONE_REAL_MODELS": "1"}),
    ("nc_025_01_blank_key", HAIKU, {"ONE_REAL_MODELS": "1", "ANTHROPIC_API_KEY": "  "}),
])
def test_nc_025_01_build_adapter_fails_closed(case, key, env):
    provider = Provider()
    with pytest.raises(model_catalog.ProviderDisabled):
        model_catalog.build_adapter(key, env=env, http_client=client(provider))
    assert provider.requests == [], case


def test_fake_needs_no_adapter_and_real_builds_wrapper():
    assert model_catalog.build_adapter("fake", env={}) is None
    adapter = model_catalog.build_adapter(HAIKU, env=ENABLED, http_client=client(Provider()))
    assert isinstance(adapter, RealProviderModel) and (adapter.system, adapter.model_name) == ("anthropic", "claude-haiku-5-5")
    with pytest.raises(TypeError):
        RealProviderModel(model_catalog.ModelSpec(HAIKU, "anthropic", "claude-haiku-5-5", "x", 0, 0), adapter.wrapped)


def test_estimate_is_bounded_and_large_prompts_are_refused():
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    small = [ModelRequest(parts=[UserPromptPart(content="xin chào")])]
    assert estimate_input_tokens(small, None) == model_catalog.INPUT_OVERHEAD_TOKENS + model_catalog.FRAMING_ANNOUNCEMENT_TOKENS + len("xin chào".encode())
    adapter = model_catalog.build_adapter(HAIKU, env=ENABLED, http_client=client(Provider()))
    big = [ModelRequest(parts=[UserPromptPart(content="x" * (model_catalog.MAX_INPUT_TOKENS + 1))])]
    with pytest.raises(InputTooLarge):
        adapter.estimate_minor(big, None)


@pytest.mark.parametrize("key", [HAIKU, LUNA])
def test_nc_025_10_adapter_overrides_caller_settings(key):
    from pydantic_ai.messages import ModelRequest, UserPromptPart
    from pydantic_ai.models import ModelRequestParameters

    provider = Provider(payload={"ok": True})
    adapter = model_catalog.build_adapter(key, env=ENABLED, http_client=client(provider))
    settings = {"max_tokens": 999_999, "extra_body": {"max_tokens": 999_999, "max_output_tokens": 999_999},
                "extra_headers": {"x-smuggled": "1"}, "extra_query": {"smuggled": "1"},
                "openai_service_tier": "priority", "anthropic_service_tier": "auto"}
    asyncio.run(adapter.request([ModelRequest(parts=[UserPromptPart(content="hi")])], settings, ModelRequestParameters()))
    [(_host, _path, headers, body)] = provider.requests
    assert body.get("max_tokens", body.get("max_output_tokens")) == model_catalog.MAX_OUTPUT_TOKENS
    assert "x-smuggled" not in headers and 999_999 not in body.values()
    assert "service_tier" not in body and "smuggled" not in str(provider.requests[0])

    async def stream():
        async with adapter.request_stream([], settings, ModelRequestParameters()):
            pass

    with pytest.raises(NotImplementedError):
        asyncio.run(stream())
    assert len(provider.requests) == 1


class Flaky(Provider):
    """First attempt fails the way a billed-but-lost request can; later attempts succeed."""

    def __init__(self, failure):
        super().__init__(payload={"ok": True})
        self.failure = failure

    def __call__(self, request):
        if not self.requests:
            self.requests.append((request.url.host, request.url.path, request.headers, json.loads(request.content)))
            if self.failure == "connect":
                raise httpx2.ConnectError("connection reset", request=request)
            return httpx2.Response(500, json={"error": {"type": "api_error", "message": "boom"}})
        return super().__call__(request)


@pytest.mark.parametrize("key", [HAIKU, LUNA])
@pytest.mark.parametrize("failure", ["status_500", "connect"])
def test_nc_025_13_sdk_never_retries_one_reservation(key, failure):
    from pydantic_ai.messages import ModelRequest, UserPromptPart
    from pydantic_ai.models import ModelRequestParameters

    provider = Flaky(failure)
    adapter = model_catalog.build_adapter(key, env=ENABLED, http_client=client(provider))
    with pytest.raises(Exception):  # noqa: B017 - provider error type differs per SDK
        asyncio.run(adapter.request([ModelRequest(parts=[UserPromptPart(content="hi")])], {}, ModelRequestParameters()))
    assert len(provider.requests) == 1


def test_nc_025_14_api_keys_reach_only_the_worker_container():
    import pathlib
    import re

    compose = (pathlib.Path(__file__).resolve().parents[2] / "compose.yaml").read_text(encoding="utf-8")
    assert "env_file" not in compose  # .env holds every secret; services get only what they declare
    services = re.split(r"\n  (?=[a-z]+:\n)", compose.split("services:\n", 1)[1].split("\nvolumes:", 1)[0])
    holders = {block.split(":", 1)[0].strip() for block in services
               if "ANTHROPIC_API_KEY" in block or "OPENAI_API_KEY" in block or "ONE_REAL_MODELS" in block}
    assert holders == {"worker"}


def test_instructions_are_counted_in_the_estimate():
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    message = ModelRequest(parts=[UserPromptPart(content="a")], instructions="b" * 5000)
    assert estimate_input_tokens([message], None) == model_catalog.INPUT_OVERHEAD_TOKENS + model_catalog.FRAMING_ANNOUNCEMENT_TOKENS + 1 + 5000


# --- worker end to end with mocked provider HTTP ---------------------------------------

def test_nc_025_02_worker_fails_closed_without_switch(rctx):
    ctx = rctx
    set_model(ctx, HAIKU)
    provider = Provider()
    run, error = run_handler(ctx, {"ANTHROPIC_API_KEY": "sk-ant-test"}, provider)
    assert isinstance(error, model_catalog.ProviderDisabled)
    assert provider.requests == []
    assert ledger(ctx, run) == []
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT status FROM task_runs WHERE id=:id"), {"id": run["id"]}) == "failed"
        meta = c.execute(text("SELECT metadata FROM audit_events WHERE organization_id=:a AND action='model.provider_disabled'"),
                         ctx).scalar_one()
        assert meta == {"model_key": HAIKU, "reason": "real models are disabled on this worker"}
        assert c.scalar(text("SELECT reserved_minor FROM budget_accounts WHERE id=:id"), {"id": ctx["accounts"]["agent"]}) == 0


@pytest.mark.parametrize("key, host, path", [
    (HAIKU, "api.anthropic.com", "/v1/messages"),
    (LUNA, "api.openai.com", "/v1/responses"),
])
def test_nc_025_03_real_call_is_capped_and_charged_at_catalog_price(rctx, key, host, path):
    ctx = rctx
    set_model(ctx, key)
    provider = Provider(usage=(1200, 300))
    run, error = run_handler(ctx, ENABLED, provider)
    assert error is None
    [(req_host, req_path, _headers, body)] = provider.requests
    assert (req_host, req_path) == (host, path)
    assert body.get("max_tokens", body.get("max_output_tokens")) == model_catalog.MAX_OUTPUT_TOKENS
    assert not body.get("stream")
    spec = model_catalog.CATALOG[key]
    expected = spec.cost_minor(1200, 300)
    rows = ledger(ctx, run)
    assert sorted(r["kind"] for r in rows) == ["actual", "release", "reserve"]
    usage = next(r for r in rows if r["kind"] == "actual")
    reservation = next(r for r in rows if r["kind"] == "reserve")
    assert (usage["provider"], usage["model"], usage["amount_minor"], usage["tokens_in"], usage["tokens_out"]) == (
        spec.provider, spec.model, expected, 1200, 300)
    assert reservation["amount_minor"] >= expected  # reserved worst case covers the measured cost
    [report] = test_research_agent.reports(ctx)
    assert report["actual_minor"] == expected and report["report"]["findings"] == VALID["findings"]
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT spent_minor FROM budget_accounts WHERE id=:id"), {"id": ctx["accounts"]["agent"]}) == expected
        assert c.scalar(text("SELECT reserved_minor FROM budget_accounts WHERE id=:id"), {"id": ctx["accounts"]["agent"]}) == 0
        events = json.dumps([r[0] for r in c.execute(text("SELECT metadata FROM audit_events WHERE organization_id=:a"), ctx)])
    assert "sk-ant-test" not in events and "sk-openai-test" not in events


def test_nc_025_04_missing_usage_blocks_task(rctx):
    ctx = rctx
    set_model(ctx, HAIKU)
    run, error = run_handler(ctx, ENABLED, Provider(usage=(0, 0)))
    assert error is None  # the gateway marks usage unknown and blocks the task itself
    with ctx["admin"].connect() as c:
        status = c.execute(text("SELECT status,error_code FROM task_runs WHERE id=:id"), {"id": run["id"]}).one()
        assert (status.status, status.error_code) == ("failed", "usage_unknown")
        assert c.scalar(text("SELECT state FROM tasks WHERE id=:id"), {"id": ctx["worker_task"]}) == "blocked"
        # The reservation stays held until an operator reconciles the unknown usage.
        assert c.scalar(text("SELECT reserved_minor FROM budget_accounts WHERE id=:id"), {"id": ctx["accounts"]["agent"]}) > 0
    assert test_research_agent.reports(ctx) == []


def test_nc_025_05_oversized_prompt_refused_before_reservation(rctx):
    ctx = rctx
    provider = Provider()
    adapter = model_catalog.build_adapter(HAIKU, env=ENABLED, http_client=client(provider))
    with tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        run = worker.claim(c, uuid4(), lease_seconds=30, run_timeout=60, agent_only=True)
    claimed = ClaimedRun(TenantContext(ctx["a"]), run["id"], run["worker_id"], run["agent_id"])
    prompt = "x" * (model_catalog.MAX_INPUT_TOKENS + 10)
    with pytest.raises(InputTooLarge):
        asyncio.run(research_agent.generate(ModelGateway(engine(), claimed), adapter, prompt))
    assert provider.requests == [] and ledger(ctx, run) == []


def test_nc_025_06_budget_too_small_for_worst_case_makes_no_call(rctx):
    ctx = rctx
    set_model(ctx, "anthropic:claude-sonnet-5-5")
    with ctx["admin"].begin() as c:
        c.execute(text("UPDATE budget_accounts SET limit_minor=100 WHERE id=:id"), {"id": ctx["accounts"]["agent"]})
    provider = Provider()
    run, error = run_handler(ctx, ENABLED, provider)
    assert error is not None and provider.requests == [] and ledger(ctx, run) == []


# --- API: owner-only choice, catalog, database guard ------------------------------------

def test_nc_025_07_only_owner_changes_model_and_it_is_audited(budget_context):
    ctx = budget_context
    agent = ctx["agent"]
    member = sign_in(ctx, "viewer")
    catalog = member.get("/org/model-catalog")
    assert catalog.status_code == 200 and [row["key"] for row in catalog.json()] == list(model_catalog.MODEL_KEYS)
    for role in ("viewer", "operator", "admin"):
        set_role(ctx, role)
        assert member.post(f"/org/agents/{agent}/model", json={"model_key": HAIKU}).status_code == 403, role
    owner = sign_in(ctx)
    assert owner.post(f"/org/agents/{agent}/model", json={"model_key": "anthropic:claude-opus-5-5"}).status_code == 422
    assert owner.post(f"/org/agents/{agent}/model", json={"model_key": HAIKU, "extra": 1}).status_code == 422
    assert owner.post(f"/org/agents/{uuid4()}/model", json={"model_key": HAIKU}).status_code == 404
    response = owner.post(f"/org/agents/{agent}/model", json={"model_key": HAIKU})
    assert response.status_code == 200 and response.json()["model_key"] == HAIKU
    assert owner.post(f"/org/agents/{agent}/model", json={"model_key": HAIKU}).status_code == 200  # no-op
    listed = {row["id"]: row["model_key"] for row in owner.get("/org/agents").json()}
    assert listed[str(agent)] == HAIKU and listed[str(ctx["agent2"])] == "fake"
    with ctx["admin"].connect() as c:
        rows = c.execute(text("SELECT metadata FROM audit_events WHERE organization_id=:a AND action='agent.model'"), ctx).scalars().all()
    assert rows == [{"from": "fake", "to": HAIKU}]


def test_nc_025_08_other_tenant_agent_is_not_found(budget_context):
    ctx = budget_context
    other = uuid4()
    with ctx["admin"].begin() as c:
        c.execute(text("INSERT INTO agents(id,organization_id,role_key,status) VALUES (:id,:b,'research','active')"),
                  {"id": other, "b": ctx["b"]})
    owner = sign_in(ctx)
    assert owner.post(f"/org/agents/{other}/model", json={"model_key": HAIKU}).status_code == 404
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT model_key FROM agents WHERE id=:id"), {"id": other}) == "fake"


def test_nc_025_09_database_rejects_unreviewed_model_key(budget_context):
    ctx = budget_context
    with pytest.raises(DBAPIError), tenant_transaction(engine(), TenantContext(ctx["a"])) as c:
        c.execute(text("UPDATE agents SET model_key='anthropic:claude-opus-5-5' WHERE id=:id"), {"id": ctx["agent"]})


def test_downgrade_refuses_while_agents_use_real_models(budget_context):
    ctx = budget_context
    set_model(ctx, LUNA)
    result = subprocess.run(["alembic", "downgrade", "015_agent_admin"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "agents use real models" in result.stderr
    with ctx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "026_strategy_product_engineering"
        assert c.scalar(text("SELECT model_key FROM agents WHERE id=:id"), {"id": ctx["agent"]}) == LUNA
