import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { paceBody, validMonth } from "../../lib/contentplan.mjs";

// ONE-215: posts a week per channel for the rest of one month's plan (internal only, nothing is posted).
export const POST = formAction(async ({ form, token, headers }) => {
  const month = form.get("month");
  const body = paceBody(form);
  if (!body) return { back: validMonth(month) ? `/content-plan?month=${month}` : "/content-plan", error: "input" };
  const back = `/content-plan?month=${body.month}`;
  if (Object.keys(body).length === 1) return { back, ok: "plan_pace_same" };
  const r = await apiPost("/org/content-plan/pace", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back, ok: r.body?.kept_over > 0 ? "plan_pace_kept" : "plan_pace" } : { back, status: r.status, error: errorCode(r.status) };
});
