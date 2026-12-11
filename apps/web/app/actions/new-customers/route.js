import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { approveBody, backTo } from "../../lib/newcustomers.mjs";

// ONE-104: the owner approves last month's new customers once. Nothing is sent; ONE bills from the approved number.
export const POST = formAction(async ({ form, token, headers }) => {
  const body = approveBody(form);
  const back = backTo(body?.month ?? form.get("month"));
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/new-customer-reviews", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back, ok: "new_customers_approved" } : { back, status: r.status, error: errorCode(r.status) };
});
