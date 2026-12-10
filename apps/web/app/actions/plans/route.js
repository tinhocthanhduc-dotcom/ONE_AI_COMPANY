import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { filterOf, planChange } from "../../lib/plans.mjs";

// ONE-087: the owner confirms, corrects, pauses or dismisses a recurring ink plan (admin+). Nothing is sent outside.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = `/plans?status=${filterOf(form.get("filter"))}`;
  const request = planChange(form);
  if (!request) return { back, error: "input" };
  const [path, body, ok] = request;
  const r = await apiPost(path, token, body, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back, ok } : { back, status: r.status, error: errorCode(r.status) };
});
