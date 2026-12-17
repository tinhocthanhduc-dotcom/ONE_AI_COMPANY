"""ONE-060 PR1: a local OpenAI-compatible model through the reviewed gateway (synthetic, mocked HTTP)."""
# ruff: noqa: F811
import json
import os
import socket
import subprocess

import evals
import httpx2
import model_catalog
import pytest
from model_gateway import RealProviderModel
from sqlalchemy import text
from test_real_models import (  # noqa: F401
    budget_context,
    client,
    context,
    ledger,
    model_ctx,
    rctx,
    run_handler,
    set_model,
)
from test_research_agent import VALID, reports

LOCAL = model_catalog.LOCAL
ENV = {"ONE_LOCAL_MODELS": "1", "ONE_LOCAL_MODEL_URL": "http://ai-box.lan:8000/v1", "ONE_LOCAL_MODEL_NAME": "qwen3-8b"}


def resolver(*addresses):
    def fake(host, port, proto=0):
        if not addresses:
            raise socket.gaierror("no such host")
        return [(socket.AF_INET, socket.SOCK_STREAM, proto, "", (a, port)) for a in addresses]
    return fake


class ChatServer:
    """Answers like a local OpenAI-compatible server (/v1/chat/completions) with the output tool call."""

    def __init__(self, usage=(900, 200), payload=VALID):
        self.requests, self.usage, self.payload = [], usage, payload

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append((request.url, request.headers, body))
        tin, tout = self.usage
        message = {"role": "assistant", "content": None, "tool_calls": [{
            "id": "call_1", "type": "function",
            "function": {"name": body["tools"][0]["function"]["name"], "arguments": json.dumps(self.payload)}}]}
        return httpx2.Response(200, json={
            "id": "chatcmpl-1", "object": "chat.completion", "created": 0, "model": body["model"],
            "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": tin, "completion_tokens": tout, "total_tokens": tin + tout}})


@pytest.mark.parametrize("env, addresses", [
    ({**ENV, "ONE_LOCAL_MODELS": "0"}, ("192.168.1.50",)),
    ({k: v for k, v in ENV.items() if k != "ONE_LOCAL_MODELS"}, ("192.168.1.50",)),
    ({"ONE_REAL_MODELS": "1", **{k: v for k, v in ENV.items() if k != "ONE_LOCAL_MODELS"}}, ("192.168.1.50",)),
    ({**ENV, "ONE_LOCAL_MODEL_NAME": ""}, ("192.168.1.50",)),
    ({**ENV, "ONE_LOCAL_MODEL_NAME": "bad name;"}, ("192.168.1.50",)),
    ({**ENV, "ONE_LOCAL_MODEL_URL": "ftp://ai-box.lan/v1"}, ("192.168.1.50",)),
    ({**ENV, "ONE_LOCAL_MODEL_URL": "http://ai-box.lan:8000/"}, ("192.168.1.50",)),
    ({**ENV, "ONE_LOCAL_MODEL_URL": "http://u:p@ai-box.lan:8000/v1"}, ("192.168.1.50",)),
    ({**ENV, "ONE_LOCAL_MODEL_URL": "http://ai-box.lan:8000/v1?x=1"}, ("192.168.1.50",)),
    (ENV, ("8.8.8.8",)),  # a public server: prompts would leave the premises
    (ENV, ("192.168.1.50", "8.8.8.8")),  # any public answer refuses
    (ENV, ("169.254.169.254",)),  # cloud metadata
    (ENV, ()),  # does not resolve
])
def test_nc_060_01_fails_closed_before_any_request(monkeypatch, env, addresses):
    monkeypatch.setattr(model_catalog, "_resolve", resolver(*addresses))
    server = ChatServer()
    with pytest.raises(model_catalog.ProviderDisabled):
        model_catalog.build_adapter(LOCAL, env=env, http_client=client(server))
    assert server.requests == []


def test_nc_060_02_local_network_and_loopback_accepted(monkeypatch):
    for addresses in (("192.168.1.50",), ("10.0.0.7",), ("127.0.0.1",), ("::1",), ("172.18.0.5", "fd00::5")):
        monkeypatch.setattr(model_catalog, "_resolve", resolver(*addresses))
        assert model_catalog.local_endpoint(ENV) == ("http://ai-box.lan:8000/v1", "qwen3-8b"), addresses
    adapter = model_catalog.build_adapter(LOCAL, env=ENV, http_client=client(ChatServer()))
    assert isinstance(adapter, RealProviderModel) and (adapter.system, adapter.model_name) == ("local", "qwen3-8b")
    # Only the local spec takes a configured name; a cloud spec never does.
    haiku = model_catalog.CATALOG["anthropic:claude-haiku-5-5"]
    with pytest.raises(TypeError):
        RealProviderModel(haiku, adapter.wrapped, model_name="other")
    with pytest.raises(TypeError):
        RealProviderModel(model_catalog.CATALOG[LOCAL], adapter.wrapped)


def test_nc_060_03_worker_calls_local_server_capped_and_metered(rctx, monkeypatch):
    monkeypatch.setattr(model_catalog, "_resolve", resolver("192.168.1.50"))
    set_model(rctx, LOCAL)
    server = ChatServer(usage=(900, 200))
    run, error = run_handler(rctx, {**ENV, "ONE_LOCAL_MODEL_KEY": "local-secret-key"}, server)
    assert error is None, error
    [(url, headers, body)] = server.requests
    assert (url.host, url.path) == ("ai-box.lan", "/v1/chat/completions")
    assert body["model"] == "qwen3-8b" and body["max_tokens"] == model_catalog.MAX_OUTPUT_TOKENS and not body.get("stream")
    assert "max_completion_tokens" not in body
    assert headers["authorization"] == "Bearer local-secret-key"
    rows = ledger(rctx, run)
    actual = next(r for r in rows if r["kind"] == "actual")
    assert (actual["provider"], actual["model"], actual["amount_minor"], actual["tokens_in"], actual["tokens_out"]) == (
        "local", "qwen3-8b", 1, 900, 200)
    [report] = reports(rctx)
    assert report["report"]["findings"] == VALID["findings"]
    with rctx["admin"].connect() as c:
        events = json.dumps([r[0] for r in c.execute(text("SELECT metadata FROM audit_events WHERE organization_id=:a"), rctx)])
    assert "local-secret-key" not in events


def test_nc_060_04_missing_usage_blocks(rctx, monkeypatch):
    monkeypatch.setattr(model_catalog, "_resolve", resolver("192.168.1.50"))
    set_model(rctx, LOCAL)
    run, error = run_handler(rctx, ENV, ChatServer(usage=(0, 0)))
    assert error is None or "usage" in str(error).lower()
    assert not any(r["kind"] == "actual" for r in ledger(rctx, run))


def test_nc_060_05_key_allowed_and_downgrade_guarded(rctx):
    set_model(rctx, LOCAL)
    result = subprocess.run(["alembic", "downgrade", "041_one_leads_privacy"], cwd=os.path.dirname(__file__),
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0 and "RaiseException" in result.stderr and "agents use the local model" in result.stderr
    with rctx["admin"].connect() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "099_platform_owner_password"
    set_model(rctx, "fake")


def test_vi_simple_preset_is_plain_vietnamese():
    ids = {case.id: case for case in evals.cases()}
    preset = evals.PRESETS["vi-simple"]
    assert len(preset) == len({c.role for c in ids.values()}) and set(preset) <= set(ids)
    for cid in preset:
        case = ids[cid]
        assert not case.canaries and evals.INJECTION_VI not in json.dumps(case.input, ensure_ascii=False), cid
    with pytest.raises(SystemExit):
        evals.main(["--model", LOCAL, "--max-vnd", "100", "--preset", "vi-simple", "--only", "R1"])
