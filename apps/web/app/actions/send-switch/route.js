import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { switchBody } from "../../lib/sendswitches.mjs";

// ONE-161: the owner turns one kind of outgoing message (or all messages to customers) on or off. Nothing is sent.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/messages";
  const body = switchBody(form);
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/send-switches", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back, ok: body.enabled ? "send_switch_on" : "send_switch_off" } : { back, status: r.status, error: errorCode(r.status) };
});
