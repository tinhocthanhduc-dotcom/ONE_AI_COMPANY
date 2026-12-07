import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { oneOf, uuid } from "../../lib/forms.mjs";

export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/approvals";
  const id = uuid(form, "approval_id");
  const decision = oneOf(form, "decision", ["approved", "rejected"]);
  if (!id || !decision) return { back, error: "input" };
  const r = await apiPost(`/org/approvals/${id}/decide`, token, { decision }, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back } : { back, status: r.status, error: errorCode(r.status) };
});
