import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { oneOf, uuid } from "../../lib/forms.mjs";

export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/agents";
  const id = uuid(form, "agent_id");
  const status = oneOf(form, "status", ["active", "suspended"]);
  if (!id || !status) return { back, error: "input" };
  const r = await apiPost(`/org/agents/${id}/status`, token, { status }, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back } : { back, status: r.status, error: errorCode(r.status) };
});
