import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { webFormBody } from "../../lib/outbound.mjs";

// ONE-118: the owner saves the website's inquiry feed address and its key (sealed by the API).
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/channels";
  const body = webFormBody(form);
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/channels/web-form", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back, ok: "web_form_connected" } : { back, status: r.status, error: errorCode(r.status) };
});
