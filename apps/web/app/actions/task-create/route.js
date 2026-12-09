import { apiGet, apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { field, taskInput, uuid } from "../../lib/forms.mjs";

const KEY = /^[A-Za-z0-9-]{16,64}$/;

// Create the task for an agent, then move it draft → ready so the worker picks it up.
// The form carries a one-time key, so a double submit returns the same task.
export const POST = formAction(async ({ form, token, headers }) => {
  const agentId = uuid(form, "agent_id");
  // ONE-076: on an error go back to step 2 of the same agent (the id is a checked UUID).
  const back = agentId ? `/tasks/new?agent=${agentId}` : "/tasks/new";
  const title = field(form, "title", 500);
  const key = form.get("key");
  if (!agentId || !title || typeof key !== "string" || !KEY.test(key)) return { back, error: "input" };
  const agents = await apiGet("/org/agents", token);
  if (agents.status !== 200) return { back, status: agents.status, error: errorCode(agents.status) };
  const agent = Array.isArray(agents.body) ? agents.body.find((a) => a?.id === agentId && a?.status === "active") : null;
  const input = agent ? taskInput(agent.role_key, form) : null;
  if (!input) return { back, error: "input" };
  const ip = forwardIpHeader(headers);
  const created = await apiPost("/org/tasks", token, { title, input, assignee_type: "agent", agent_id: agentId },
    { idempotencyKey: `web-task-${key}`, headers: ip });
  if (created.status !== 201 && created.status !== 200) return { back, status: created.status, error: errorCode(created.status) };
  const task = created.body;
  const done = `/tasks/${task.id}`;
  if (task.state !== "draft") return { back: done };
  const queued = await apiPost(`/org/tasks/${task.id}/transition`, token, { to: "ready", expected_version: task.version }, { headers: ip });
  return queued.status === 200 ? { back: done } : { back: done, status: queued.status, error: errorCode(queued.status) };
});
