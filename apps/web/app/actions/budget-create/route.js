import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { MAX_BUDGET, oneOf, positiveInt, uuid, vnMonthStart } from "../../lib/forms.mjs";

// Monthly budget for the current month (Vietnam time), in đồng.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/setup";
  const scope = oneOf(form, "scope", ["org", "agent"]);
  const scopeId = uuid(form, "scope_id");
  const limit = positiveInt(form, "limit", MAX_BUDGET);
  if (!scope || !scopeId || !limit) return { back, error: "input" };
  const r = await apiPost("/org/budgets", token, { scope, scope_id: scopeId, period: "month", period_start: vnMonthStart(), limit_minor: limit },
    { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back } : { back, status: r.status, error: errorCode(r.status) };
});
