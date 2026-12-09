import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { facebookConnectionBody } from "../../lib/outbound.mjs";

// ONE-049: the owner saves the Page id and its Page access token (sealed by the API).
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/channels";
  const body = facebookConnectionBody(form);
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/channels/facebook", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back, ok: "fb_connected" } : { back, status: r.status, error: errorCode(r.status) };
});
