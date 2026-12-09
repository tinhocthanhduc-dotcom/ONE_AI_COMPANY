"""Model gateway with durable, tenant-scoped budget reservations.

The caller supplies an authenticated tenant and the worker's claimed run identity;
no model output or end-user prompt is used as tenant context. Adapters: the fake model
and, since ONE-025, RealProviderModel for the reviewed catalog in model_catalog.py.
Approval-capable tools still require a separate reviewed change.
"""
import asyncio
import json
import logging
import re
from dataclasses import dataclass
from uuid import UUID, uuid5

import approvals
import audit
import budget
import model_catalog
from pydantic_ai import Agent, DeferredToolRequests
from pydantic_ai.messages import BaseToolCallPart, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.usage import RequestUsage
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

logger = logging.getLogger("one.model_gateway")
MAX_PROPOSALS = 3
MAX_EMAIL_LENGTH = 254
MAX_EMAIL_BODY_LENGTH = 32768
# ASCII dot-atom mailbox with a DNS domain, no display names or address lists.
EMAIL = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", re.ASCII)


def valid_email(value):
    return (len(value) <= MAX_EMAIL_LENGTH and EMAIL.fullmatch(value) is not None
            and len(value.split("@", 1)[0]) <= 64)


class BudgetDenied(RuntimeError):
    pass


class RunUnavailable(RuntimeError):
    pass


class UsageUnknown(RuntimeError):
    pass


@dataclass(frozen=True)
class ClaimedRun:
    """Trusted internal context from a worker claim; never construct from model output."""
    tenant: TenantContext
    run_id: UUID
    worker_id: UUID
    agent_id: UUID


class ProviderUsageModel(Model):
    """Marker only; each exact adapter class also requires an explicit review."""


class FakeProviderModel(ProviderUsageModel):
    """No network: a synthetic response and explicit synthetic token counts."""
    def __init__(self, *, response='{"result":"ok"}', tokens_in=10, tokens_out=10, delay=0, tool_name="send_email"):
        super().__init__()
        self.response = response
        self.tool_name = tool_name
        self.prompts = []  # synthetic adapter only: lets tests assert what would reach a provider
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out
        self.delay = delay
        self.calls = 0

    @property
    def model_name(self):
        return "one-fake"

    def cost_minor(self, usage):
        return 2 * (usage.input_tokens + usage.output_tokens)

    @property
    def system(self):
        return "fake"

    async def request(self, messages, model_settings, model_request_parameters):
        self.calls += 1
        self.prompts.append(_prompt_text(messages))
        if self.delay:
            await asyncio.sleep(self.delay)
        response = self.response[min(self.calls - 1, len(self.response) - 1)] if isinstance(self.response, list) else self.response
        tools = model_request_parameters.output_tools if model_request_parameters else []
        if isinstance(response, dict):
            part = ToolCallPart(self.tool_name, response, tool_call_id="fake-tool")
        else:
            part = ToolCallPart(tools[0].name, response) if tools else TextPart(response)
        return ModelResponse(parts=[part], model_name=self.model_name,
                             usage=RequestUsage(input_tokens=self.tokens_in or 0,
                                                output_tokens=self.tokens_out or 0))


def _prompt_text(messages):
    parts = []
    for message in messages or []:
        for part in getattr(message, "parts", []):
            content = getattr(part, "content", None)
            if isinstance(content, str):
                parts.append(content)
    return "\n".join(parts)


class InputTooLarge(RuntimeError):
    """The estimated prompt is above the catalog cap; refused before any reservation."""


def _text_bytes(value):
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, (dict, list, tuple)):
        return len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))
    return 0


def estimate_input_tokens(messages, parameters):
    """Upper bound on prompt tokens without a provider call.

    Byte-level tokenizers never emit more text tokens than UTF-8 bytes, so bytes of every
    message part (text, tool arguments and returns) plus the offered tool schemas, plus a
    fixed overhead for provider tool-use prompts and the framing announcement, bounds the
    billed input from above.
    """
    total = model_catalog.INPUT_OVERHEAD_TOKENS + model_catalog.FRAMING_ANNOUNCEMENT_TOKENS
    for message in messages or []:
        total += _text_bytes(getattr(message, "instructions", None))
        for part in getattr(message, "parts", []) or []:
            total += _text_bytes(getattr(part, "content", None))
            total += _text_bytes(getattr(part, "args", None))
    for tool in list(getattr(parameters, "function_tools", []) or []) + list(getattr(parameters, "output_tools", []) or []):
        total += _text_bytes(tool.name) + _text_bytes(getattr(tool, "description", None) or "")
        total += _text_bytes(getattr(tool, "parameters_json_schema", None) or {})
    return total


ALLOWED_SETTINGS = frozenset({"temperature"})


class RealProviderModel(WrapperModel, ProviderUsageModel):
    """A reviewed provider model from model_catalog. Only used through GuardedModel.

    Output length is capped on every request, so the reservation (estimated input plus
    maximum output at catalog prices) is an upper bound on the measured cost.
    """
    def __init__(self, spec, inner, *, sdk=None, model_name=None):
        if spec.key not in model_catalog.CATALOG or model_catalog.CATALOG[spec.key] is not spec:
            raise TypeError("model spec is not in the reviewed catalog")
        if (model_name is not None) != (spec.provider == "local"):
            raise TypeError("only a local model takes its name from configuration")
        super().__init__(inner)
        self.spec = spec
        self._model_name = model_name or spec.model
        self.timeout = model_catalog.TIMEOUT_SECONDS
        self._sdk = sdk  # set only when this worker created the SDK client and must close it

    async def aclose(self):
        """Close an SDK client this worker owns, inside the loop that used it (ONE-028)."""
        sdk, self._sdk = self._sdk, None
        if sdk is not None:
            await sdk.close()

    @property
    def model_name(self):
        return self._model_name

    @property
    def system(self):
        return self.spec.provider

    def estimate_minor(self, messages, parameters):
        tokens = estimate_input_tokens(messages, parameters)
        if tokens > model_catalog.MAX_INPUT_TOKENS:
            raise InputTooLarge("estimated prompt exceeds the reviewed cap")
        return self.spec.cost_minor(tokens, model_catalog.MAX_OUTPUT_TOKENS)

    def cost_minor(self, usage):
        return self.spec.cost_minor(usage.input_tokens, usage.output_tokens)

    async def request(self, messages, model_settings, model_request_parameters):
        # Allowlist: any other setting (service tier, extra_body/query/headers, ...) can change
        # price or request shape past review, so it is dropped.
        settings = {k: v for k, v in (model_settings or {}).items() if k in ALLOWED_SETTINGS}
        settings["max_tokens"] = model_catalog.MAX_OUTPUT_TOKENS  # never more than reserved for
        return await self.wrapped.request(messages, settings, model_request_parameters)

    def request_stream(self, *args, **kwargs):
        raise NotImplementedError("streaming is not supported")


REVIEWED_USAGE_ADAPTERS = frozenset({FakeProviderModel, RealProviderModel})
TOOL_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class ToolDenied(RuntimeError):
    """The model asked for a tool that was not offered for this request."""


def _offered_tools(parameters):
    if parameters is None:
        return frozenset()
    tools = list(getattr(parameters, "function_tools", []) or []) + list(getattr(parameters, "output_tools", []) or [])
    return frozenset(tool.name for tool in tools)


def check_usage_adapter(model):
    if isinstance(model, (FunctionModel, TestModel)) or not isinstance(model, ProviderUsageModel):
        raise TypeError("model does not provide verified provider usage")
    if type(model) not in REVIEWED_USAGE_ADAPTERS:
        raise TypeError("adapter class has not been reviewed")


def _active_run(conn, context):
    # Lock task before run, matching worker's lock order. RLS binds all reads to tenant.
    row = conn.execute(text("""SELECT t.id AS task_id, r.attempt FROM task_runs r
        JOIN tasks t ON t.organization_id=r.organization_id AND t.id=r.task_id
        JOIN organizations o ON o.id=r.organization_id
        WHERE r.id=:run AND r.worker_id=:worker AND r.agent_id=:agent AND r.status='running' AND t.state='running'
          AND o.status='active' AND r.lease_expires_at>clock_timestamp()
          AND r.deadline_at>clock_timestamp() FOR UPDATE OF t, r"""),
        {"run": context.run_id, "worker": context.worker_id, "agent": context.agent_id}).mappings().first()
    if row is None:
        raise RunUnavailable("run is missing, belongs to another tenant/worker, or is no longer active")
    return row


class GuardedModel(WrapperModel):
    def __init__(self, model, engine, context, step, *, estimate_minor=2000, timeout=0.5):
        check_usage_adapter(model)
        if not isinstance(step, str) or not step or len(step) > 128:
            raise ValueError("invalid step")
        if isinstance(estimate_minor, bool) or not isinstance(estimate_minor, int) or estimate_minor <= 0 or timeout <= 0:
            raise ValueError("invalid cost estimate or timeout")
        super().__init__(model)
        self.engine, self.context, self.step = engine, context, step
        self.estimate_minor, self.timeout = estimate_minor, timeout
        self.sequence = 0

    async def request(self, messages, model_settings, model_request_parameters):
        # Capture and revalidate: replacing wrapped after construction must not bypass the guard.
        model = self.wrapped
        check_usage_adapter(model)
        if model_request_parameters is not None and getattr(model_request_parameters, "native_tools", None):
            # Provider-executed tools bypass ONE's allowlist and approval flow.
            raise ToolDenied("native tools are not supported")
        context = self.context
        real = isinstance(model, RealProviderModel)
        # Real adapters: reserve the worst case for this exact request (refused if too large).
        estimate = model.estimate_minor(messages, model_request_parameters) if real else self.estimate_minor
        timeout = model.timeout if real else self.timeout
        with tenant_transaction(self.engine, context.tenant) as conn:
            run = _active_run(conn, context)
            call_id = uuid5(context.run_id, f"{run['attempt']}:{self.step}:{self.sequence}")
            self.sequence += 1
            if not budget.reserve(conn, context.tenant.organization_id, context.agent_id, call_id,
                                  estimate, context.run_id, model.system, model.model_name):
                raise BudgetDenied("budget unavailable")
            audit.record(conn, context.tenant.organization_id, "model.call_started", actor_type="system",
                         target_type="task_run", target_id=context.run_id, metadata={"call_id": str(call_id)})
        try:
            response = await asyncio.wait_for(model.request(messages, model_settings, model_request_parameters),
                                              timeout)
            usage = response.usage
            if (usage.unmeasured_requests or not isinstance(usage.input_tokens, int)
                or not isinstance(usage.output_tokens, int) or usage.input_tokens <= 0 or usage.output_tokens <= 0):
                raise UsageUnknown("provider usage unavailable")
        except BaseException:
            # Once a request was initiated, errors/cancellation can hide provider usage.
            with tenant_transaction(self.engine, context.tenant) as conn:
                budget.mark_usage_unknown(conn, context.tenant.organization_id, call_id)
                audit.record(conn, context.tenant.organization_id, "model.call_unknown", actor_type="system",
                             target_type="task_run", target_id=context.run_id, metadata={"call_id": str(call_id)})
            raise
        # Even a run that lost its lease must be charged when measured usage is known.
        try:
            with tenant_transaction(self.engine, context.tenant) as conn:
                if not budget.reconcile(conn, context.tenant.organization_id, call_id,
                                        model.cost_minor(usage),
                                        usage.input_tokens, usage.output_tokens):
                    raise RuntimeError("reservation already reconciled")
                audit.record(conn, context.tenant.organization_id, "model.call_completed", actor_type="system",
                             target_type="task_run", target_id=context.run_id, metadata={"call_id": str(call_id)})
        except Exception:
            # Reconciliation and its audit rolled back. Preserve the hold and stop
            # the run in a fresh transaction if its lease is still valid.
            try:
                with tenant_transaction(self.engine, context.tenant) as conn:
                    budget.mark_usage_unknown(conn, context.tenant.organization_id, call_id)
            except Exception:  # noqa: BLE001 - preserve the original reconciliation failure
                # DB/audit failures or an already-settled call can prevent this;
                # never hide the original error or release a reservation here.
                logger.error("unable to mark model call usage unknown")
            raise
        # Tool allowlist is enforced outside the model: only tools offered in this request may be called.
        offered = _offered_tools(model_request_parameters)
        # Any non-function tool call (e.g. provider-native) is denied even if its name matches.
        denied = [p.tool_name for p in response.parts if isinstance(p, BaseToolCallPart)
                  and (type(p) is not ToolCallPart or p.tool_name not in offered)]
        if denied:
            names = [name if isinstance(name, str) and TOOL_NAME.match(name) else "invalid" for name in denied][:5]
            with tenant_transaction(self.engine, context.tenant) as conn:
                audit.record(conn, context.tenant.organization_id, "model.tool_denied", actor_type="system",
                             target_type="task_run", target_id=context.run_id,
                             metadata={"call_id": str(call_id), "tools": names})
            raise ToolDenied("model requested a tool outside the allowlist")
        with tenant_transaction(self.engine, context.tenant) as conn:
            _active_run(conn, context)
        return response

    def request_stream(self, *args, **kwargs):
        raise NotImplementedError("streaming is not supported")

    async def count_tokens(self, *args, **kwargs):
        raise NotImplementedError("count_tokens is not supported")

    async def compact_messages(self, *args, **kwargs):
        raise NotImplementedError("compaction is not supported")

    async def batch_encode(self, *args, **kwargs):
        raise NotImplementedError("batch is not supported")

    async def batch_create(self, *args, **kwargs):
        raise NotImplementedError("batch is not supported")

    async def batch_status(self, *args, **kwargs):
        raise NotImplementedError("batch is not supported")

    async def batch_results(self, *args, **kwargs):
        raise NotImplementedError("batch is not supported")

    async def batch_cancel(self, *args, **kwargs):
        raise NotImplementedError("batch is not supported")

    async def cancel_suspended_response(self, *args, **kwargs):
        raise NotImplementedError("suspended responses are not supported")


class ModelGateway:
    """Build a guarded model for an internally claimed run and an approved fake adapter."""
    def __init__(self, engine, context: ClaimedRun):
        self.engine, self.context = engine, context

    def model(self, step, adapter, *, estimate_minor=2000, timeout=0.5):
        """Use each step once per task-run attempt.

        A request from a new model for a previously used step is rejected with
        "call already reserved" before calling the provider. Retries within one model use
        separate call IDs.
        """
        return GuardedModel(adapter, self.engine, self.context, step,
                            estimate_minor=estimate_minor, timeout=timeout)


async def run_with_approval(gateway: ModelGateway, step: str, adapter: FakeProviderModel, prompt: str):
    """Run a fake agent; model-proposed email becomes an approval, never a tool execution.

    The approval record is pending; outbound_actions is only created by the existing
    approval decision flow after a human approval. Prompt/output are not audited.
    """
    agent = Agent(output_type=[str, DeferredToolRequests], retries=0)

    @agent.tool_plain(requires_approval=True)
    def send_email(to: str, body: str) -> str:
        raise RuntimeError("send_email must never run in the agent")

    result = await agent.run(prompt, model=gateway.model(step, adapter))
    if not isinstance(result.output, DeferredToolRequests):
        return result.output
    requests = result.output.approvals
    if result.output.calls or any(item.tool_name != "send_email" for item in requests):
        raise ValueError("unsupported deferred tool")
    if len(requests) > MAX_PROPOSALS:
        raise ValueError("too many email proposals")
    payloads = []
    for item in requests:
        args = item.args_as_dict()
        if (set(args) != {"to", "body"} or not all(isinstance(args[k], str) and args[k] for k in args)
            or len(args["body"]) > MAX_EMAIL_BODY_LENGTH or not valid_email(args["to"])
            or not approvals.json_size_ok(args)):
            raise ValueError("invalid email proposal")
        payloads.append(args)
    ids = []
    context = gateway.context
    with tenant_transaction(gateway.engine, context.tenant) as conn:
        run = _active_run(conn, context)
        if not conn.scalar(text("SELECT EXISTS(SELECT 1 FROM agents WHERE id=:id AND status='active')"),
                           {"id": context.agent_id}):
            raise RunUnavailable("agent is not active")
        for args in payloads:
            approval = approvals.create_approval(conn, context.tenant.organization_id, run["task_id"],
                                                 "outbound.email", args, requested_by_type="agent",
                                                 requested_by=context.agent_id, ttl_hours=24)
            if approval is None:
                raise RunUnavailable("no policy for approval")
            audit.record(conn, context.tenant.organization_id, "approval.request", actor_type="agent",
                         actor_id=context.agent_id, target_type="approval", target_id=approval["id"],
                         metadata={"action_type": "outbound.email"})
            ids.append(approval["id"])
    return ids
