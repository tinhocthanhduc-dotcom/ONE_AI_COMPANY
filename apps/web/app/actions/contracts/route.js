import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { OPS, backTo } from "../../lib/contracts.mjs";

// ONE-096: contracts with customers (admin+). Nothing here sends anything outside the system.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = backTo(form);
  const op = form.get("op");
  const build = typeof op === "string" && Object.hasOwn(OPS, op) ? OPS[op] : null;
  const request = build ? build(form) : null;
  if (!request) return { back: op === "create" ? `${back}${back.includes("?") ? "&" : "?"}new=1` : back, error: "input" };
  const [path, body, ok] = request;
  const r = await apiPost(path, token, body, { headers: forwardIpHeader(headers) });
  return r.status === 200 || r.status === 201 ? { back, ok } : { back, status: r.status, error: errorCode(r.status) };
});
