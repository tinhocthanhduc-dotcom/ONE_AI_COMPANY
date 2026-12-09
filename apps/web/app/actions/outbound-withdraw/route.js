import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { uuid } from "../../lib/forms.mjs";

// ONE-046/049 (ADR-0006 L2): ask to take a post back (WordPress: to draft; Facebook: deleted). An owner approves it.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/outbound";
  const id = uuid(form, "action_id");
  if (!id) return { back, error: "input" };
  const r = await apiPost(`/org/outbound/${id}/withdraw`, token, {}, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back: "/approvals", ok: "withdraw_requested" } : { back, status: r.status, error: errorCode(r.status) };
});
