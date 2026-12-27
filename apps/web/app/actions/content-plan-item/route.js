import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { itemBody } from "../../lib/contentplan.mjs";
import { backFrom } from "../../lib/contentplanview.mjs";

// ONE-050: change or skip one content calendar item.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = backFrom(form); // ONE-238: same filters, same row
  const change = itemBody(form);
  if (!change) return { back, error: "input" };
  const r = await apiPost(`/org/content-plan/items/${change.id}`, token, change.body, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back, ok: "plan_changed" } : { back, status: r.status, error: errorCode(r.status) };
});
