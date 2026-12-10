import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { myAction } from "../../lib/staff.mjs";

// ONE-081: a staff member acts on their own case (operator+). Nothing is sent outside the system.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/my";
  const request = myAction(form);
  if (!request) return { back, error: "input" };
  const [path, body, ok] = request;
  const r = await apiPost(path, token, body, { headers: forwardIpHeader(headers) });
  return r.status === 200 || r.status === 201 ? { back, ok } : { back, status: r.status, error: errorCode(r.status) };
});
