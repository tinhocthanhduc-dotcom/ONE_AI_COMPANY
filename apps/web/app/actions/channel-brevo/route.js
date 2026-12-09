import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { brevoConnectionBody } from "../../lib/outbound.mjs";

// ONE-053: the owner saves the sender identity and the Brevo API key (sealed by the API).
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/channels";
  const body = brevoConnectionBody(form);
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/channels/brevo", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back, ok: "brevo_connected" } : { back, status: r.status, error: errorCode(r.status) };
});
