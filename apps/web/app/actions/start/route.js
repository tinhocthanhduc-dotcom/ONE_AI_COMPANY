import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { startAction } from "../../lib/start.mjs";

// ONE-231: connect KiotViet / Sapo with one form, or turn one of the first processes on or off (owner, checked by the API).
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/start";
  const request = startAction(form);
  if (!request) return { back, error: "input" };
  const [path, body] = request;
  const r = await apiPost(path, token, body, { headers: forwardIpHeader(headers) });
  if (r.status === 201) return { back, ok: "start_shop" };
  if (r.status === 200) return { back, ok: body.enabled ? "process_on" : "process_off" };
  const own = { 409: "start_source", 422: "start_key", 503: "start_secret" };
  return { back, status: r.status, error: (path.endsWith("/shop") && own[r.status]) || errorCode(r.status) };
});
