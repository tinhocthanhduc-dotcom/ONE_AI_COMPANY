import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { approveOk, approveRequest } from "../../lib/morning.mjs";

// ONE-222: the owner approves the ticked items of one list of "Duyệt buổi sáng".
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/morning";
  const request = approveRequest(form);
  if (!request) return { back, error: form.getAll("id").length ? "input" : "morning_pick" };
  const r = await apiPost(request[0], token, request[1], { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back, ok: approveOk(r.body) } : { back, status: r.status, error: errorCode(r.status) };
});
