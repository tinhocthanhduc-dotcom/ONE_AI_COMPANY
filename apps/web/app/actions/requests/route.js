import { apiPost, isUuid } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { OPS, backTo } from "../../lib/requests.mjs";

// ONE-186: every write on the owner's requests to departments (admin+). Nothing here sends anything outside the system.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = backTo(form);
  const op = form.get("op");
  const build = typeof op === "string" && Object.hasOwn(OPS, op) ? OPS[op] : null;
  const request = build ? build(form) : null;
  if (!request) return { back, error: "input" };
  const [path, body, ok] = request;
  const r = await apiPost(path, token, body, { headers: forwardIpHeader(headers) });
  if (r.status === 201 && op === "create" && isUuid(r.body?.id)) return { back: `/requests/${r.body.id}`, ok };
  return r.status === 200 || r.status === 201 ? { back, ok } : { back, status: r.status, error: errorCode(r.status) };
});
