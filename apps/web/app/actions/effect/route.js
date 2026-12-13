import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { backTo, pctBody } from "../../lib/effect.mjs";

// ONE-155: the owner sets the control-group share (old customers kept without a case). Nothing is sent.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = backTo(form.get("month"));
  const body = pctBody(form);
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/effect/settings", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back, ok: "effect_settings" } : { back, status: r.status, error: errorCode(r.status) };
});
