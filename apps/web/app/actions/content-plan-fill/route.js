import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { fillBody } from "../../lib/contentplan.mjs";

// ONE-214: one Zalo OA / Google post a day in one month's plan (internal only, nothing is posted).
export const POST = formAction(async ({ form, token, headers }) => {
  const body = fillBody(form);
  if (!body) return { back: "/content-plan", error: "input" };
  const back = `/content-plan?month=${body.month}`;
  const r = await apiPost("/org/content-plan/fill", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back, ok: "plan_filled" } : { back, status: r.status, error: errorCode(r.status) };
});
