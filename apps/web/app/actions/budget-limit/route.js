import { apiPatch } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { MAX_BUDGET, positiveInt, uuid } from "../../lib/forms.mjs";

// Change a budget's limit in đồng (owner only, enforced and audited by the API).
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/costs";
  const id = uuid(form, "budget_id");
  const limit = positiveInt(form, "limit", MAX_BUDGET);
  if (!id || !limit) return { back, error: "input" };
  const r = await apiPatch(`/org/budgets/${id}`, token, { limit_minor: limit }, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back } : { back, status: r.status, error: errorCode(r.status) };
});
