import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { AGENT_ROLES, oneOf } from "../../lib/forms.mjs";

export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/agents";
  const role = oneOf(form, "role_key", AGENT_ROLES);
  if (!role) return { back, error: "input" };
  const r = await apiPost("/org/agents", token, { role_key: role }, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back } : { back, status: r.status, error: errorCode(r.status) };
});
