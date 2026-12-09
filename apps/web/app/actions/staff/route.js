import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { profile } from "../../lib/staff.mjs";

// ONE-081: admin sets a member's department, skills and capacity.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/staff";
  const request = profile(form);
  if (!request) return { back, error: "input" };
  const [path, body, ok] = request;
  const r = await apiPost(path, token, body, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back, ok } : { back, status: r.status, error: errorCode(r.status) };
});
