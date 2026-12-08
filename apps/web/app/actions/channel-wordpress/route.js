import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { wordpressConnectionBody } from "../../lib/outbound.mjs";

// ONE-046: the owner saves the WordPress site, user and application password (sealed by the API).
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/channels";
  const body = wordpressConnectionBody(form);
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/channels/wordpress", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back, ok: "wp_connected" } : { back, status: r.status, error: errorCode(r.status) };
});
