import { apiGet, apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { WEB_DECIDABLE, oneOf, uuid } from "../../lib/forms.mjs";

// The web shows every field of a CEO subtask; other action types (outbound, dev dispatch)
// are not fully visible here, so they cannot be decided from the web. The type is read
// back from the API, never taken from the form.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/approvals";
  const id = uuid(form, "approval_id");
  const decision = oneOf(form, "decision", ["approved", "rejected"]);
  if (!id || !decision) return { back, error: "input" };
  const current = await apiGet(`/org/approvals/${id}`, token);
  if (current.status !== 200) return { back, status: current.status, error: errorCode(current.status) };
  if (!WEB_DECIDABLE.includes(current.body?.action_type)) return { back, error: "forbidden" };
  const r = await apiPost(`/org/approvals/${id}/decide`, token, { decision }, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back } : { back, status: r.status, error: errorCode(r.status) };
});
