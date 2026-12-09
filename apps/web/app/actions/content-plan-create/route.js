import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { planBody } from "../../lib/contentplan.mjs";

// ONE-050: the API builds one month's content plan (internal only, nothing is posted).
export const POST = formAction(async ({ form, token, headers }) => {
  const body = planBody(form);
  if (!body) return { back: "/content-plan", error: "input" };
  const back = `/content-plan?month=${body.month}`;
  const r = await apiPost("/org/content-plan", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back, ok: "plan_created" } : { back, status: r.status, error: errorCode(r.status) };
});
