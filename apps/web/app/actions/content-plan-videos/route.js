import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { validMonth } from "../../lib/contentplan.mjs";

// ONE-236: replace the planned videos of one month that repeat a product too soon (internal only, nothing is posted).
export const POST = formAction(async ({ form, token, headers }) => {
  const month = form.get("month");
  if (!validMonth(month)) return { back: "/content-plan", error: "input" };
  const back = `/content-plan?month=${month}`;
  const r = await apiPost("/org/content-plan/videos/refresh", token, { month }, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back, ok: r.body?.replaced > 0 ? "plan_videos" : "plan_videos_same" } : { back, status: r.status, error: errorCode(r.status) };
});
