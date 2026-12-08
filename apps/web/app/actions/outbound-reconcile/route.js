import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { oneOf, uuid } from "../../lib/forms.mjs";

// ONE-042: the owner checked the mailbox and records what happened to a send of unknown outcome.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/outbound";
  const id = uuid(form, "action_id");
  const result = oneOf(form, "result", ["sent", "failed"]);
  if (!id || !result) return { back, error: "input" };
  const r = await apiPost(`/org/outbound/${id}/reconcile`, token, { result }, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back, ok: "reconciled" } : { back, status: r.status, error: errorCode(r.status) };
});
