import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { decideRequest } from "../../lib/actionplans.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";

// ONE-239: the owner approves the ticked lines of one plan, or refuses the plan. Only approved lines reach the apps.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/action-plans";
  const { error, plan, body } = decideRequest(form);
  if (error) return { back, error };
  const r = await apiPost(`/org/action-plans/${plan}/decide`, token, body, { headers: forwardIpHeader(headers) });
  if (r.status === 200) return { back, ok: body.decision === "approve" ? "plan_approved" : "plan_rejected" };
  // 409: answered already or past its last day; 422 "nothing": every ticked line's day has passed.
  const code = r.status === 409 ? "plan_closed" : r.status === 422 ? "plan_pick" : errorCode(r.status);
  return { back, status: r.status, error: code };
});
