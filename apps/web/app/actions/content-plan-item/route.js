import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { itemBody, validMonth } from "../../lib/contentplan.mjs";

// ONE-050: change or skip one content calendar item.
export const POST = formAction(async ({ form, token, headers }) => {
  const month = form.get("month");
  const back = validMonth(month) ? `/content-plan?month=${month}` : "/content-plan";
  const change = itemBody(form);
  if (!change) return { back, error: "input" };
  const r = await apiPost(`/org/content-plan/items/${change.id}`, token, change.body, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back, ok: "plan_changed" } : { back, status: r.status, error: errorCode(r.status) };
});
