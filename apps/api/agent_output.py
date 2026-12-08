"""ONE-028: one structured-output agent run per step, shared by the four agents.

- The model may correct a rejected report once (OUTPUT_RETRIES). Each attempt is a separate
  GuardedModel request, so every attempt reserves budget before any provider call.
- Business checks (unknown metric, uncovered flag) run as an output validator, so they get
  the same single correction instead of failing the task outright.
- When the model still fails, the reason is audited as codes only: pydantic error types and
  field paths made of names declared by the report schema (anything else becomes "?"). Model text and input values never reach audit.
- A provider client this worker created is closed inside the event loop that used it, so
  asyncio.run does not leave connections to be closed on a dead loop.
"""

import re

import audit
from pydantic import ValidationError
from pydantic_ai import Agent, ModelRetry, capture_run_messages
from pydantic_ai.exceptions import ToolRetryError, UnexpectedModelBehavior
from pydantic_ai.messages import RetryPromptPart
from tenant import tenant_transaction

OUTPUT_RETRIES = 1
MAX_REASONS = 20
_SAFE_LOC = re.compile(r"^[a-z_]{1,40}$")


class OutputRejected(ValueError):
    """The model did not produce a valid report within the allowed corrections.

    The message names the last business check that failed (our own fixed text), for logs
    and tests; audit gets codes only."""


def schema_fields(output_type):
    """Every property name declared by the report model and its nested models."""
    schema = output_type.model_json_schema()
    names = set()
    for node in (schema, *schema.get("$defs", {}).values()):
        names.update(node.get("properties", {}))
    return frozenset(names)


def _loc(parts, allowed, kind):
    # Only field names declared by our schema are kept. A key the model invented (reported as
    # extra_forbidden, or any name outside the schema) could carry text, so it becomes "?".
    parts = list(parts or ())
    out = []
    for index, part in enumerate(parts):
        if isinstance(part, int) and not isinstance(part, bool):
            out.append(str(part))
        elif (isinstance(part, str) and part in allowed and _SAFE_LOC.match(part)
              and not (kind == "extra_forbidden" and index == len(parts) - 1)):
            out.append(part)
        else:
            out.append("?")
    return ".".join(out)[:120]


def _reasons_from(content, reasons, allowed):
    if isinstance(content, str):
        # Our check messages or library text that can quote model-chosen names: code only.
        reasons.append({"type": "check_failed", "loc": ""})
        return
    for error in content or ():
        if not isinstance(error, dict):
            continue
        kind = str(error.get("type", "unknown"))
        kind = kind if _SAFE_LOC.match(kind) else "unknown"
        reasons.append({"type": kind, "loc": _loc(error.get("loc"), allowed, kind)})


def _retried(part):
    # pydantic-ai 2.x records a rejected output as a ToolReturnPart with outcome "retried" or a
    # RetryFeedbackPart; RetryPromptPart is the deprecated form.
    return (isinstance(part, RetryPromptPart) or getattr(part, "outcome", None) == "retried"
            or type(part).__name__ == "RetryFeedbackPart")


def rejection_reasons(messages, final_error=None, allowed=frozenset()):
    reasons = []
    for message in messages:
        for part in getattr(message, "parts", ()):
            if _retried(part):
                _reasons_from(part.content, reasons, allowed)
    cause = getattr(final_error, "__cause__", None)
    if isinstance(cause, ToolRetryError):
        _reasons_from(cause.tool_retry.content, reasons, allowed)
    elif isinstance(cause, ValidationError):
        _reasons_from(cause.errors(include_input=False, include_url=False), reasons, allowed)
    elif isinstance(cause, ModelRetry):
        reasons.append({"type": "check_failed", "loc": ""})
    return reasons[:MAX_REASONS]


async def close_adapter(adapter):
    close = getattr(adapter, "aclose", None)
    if close is not None:
        await close()


async def run_structured(gateway, adapter, step, output_type, instructions, prompt, validate=None):
    agent = Agent(output_type=output_type, instructions=instructions, retries=OUTPUT_RETRIES)
    failed_checks = []
    if validate is not None:
        @agent.output_validator
        def _check(output):
            try:
                validate(output)
            except ValueError as exc:
                failed_checks.append(str(exc))
                raise ModelRetry(str(exc)) from exc
            return output
    try:
        with capture_run_messages() as messages:
            try:
                result = await agent.run(prompt, model=gateway.model(step, adapter))
            except UnexpectedModelBehavior as exc:
                context = gateway.context
                with tenant_transaction(gateway.engine, context.tenant) as conn:
                    audit.record(conn, context.tenant.organization_id, "agent.output_rejected",
                                 actor_type="system", target_type="task_run", target_id=context.run_id,
                                 metadata={"step": step, "max_attempts": OUTPUT_RETRIES + 1,
                                           "reasons": rejection_reasons(messages, exc, schema_fields(output_type))})
                last = f": {failed_checks[-1]}" if failed_checks else ""
                raise OutputRejected("model output was rejected after the allowed corrections" + last) from exc
        return result.output
    finally:
        await close_adapter(adapter)
