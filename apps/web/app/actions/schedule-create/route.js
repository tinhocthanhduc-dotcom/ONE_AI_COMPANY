import { apiGet, apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { uuid } from "../../lib/forms.mjs";
import { AI_COST_REMINDER, scheduleBody } from "../../lib/schedule.mjs";

// ONE-039: a schedule for an agent, or the fixed monthly AI cost reminder. Admin+ (the API checks).
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/schedules";
  let body;
  if (form.get("preset") === "ai-cost-reminder") {
    body = AI_COST_REMINDER;
  } else {
    const agentId = uuid(form, "agent_id");
    if (!agentId) return { back, error: "input" };
    const agents = await apiGet("/org/agents", token);
    if (agents.status !== 200) return { back, status: agents.status, error: errorCode(agents.status) };
    const agent = Array.isArray(agents.body) ? agents.body.find((a) => a?.id === agentId) : null;
    body = scheduleBody(form, agent);
    if (!body) return { back, error: "input" };
  }
  const r = await apiPost("/org/schedules", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back } : { back, status: r.status, error: errorCode(r.status) };
});
