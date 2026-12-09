import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { OPS, backTo, month } from "../../lib/goals.mjs";

// ONE-079: the owner sets monthly goals and KPI targets, or runs the CEO split. Nothing is sent outside.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = backTo(form);
  const m = month(form.get("month"));
  const op = form.get("op");
  const build = typeof op === "string" && Object.hasOwn(OPS, op) ? OPS[op] : null;
  const request = build && m ? build(form, m) : null;
  if (!request) return { back, error: "input" };
  const [path, body, ok] = request;
  const r = await apiPost(path, token, body, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back, ok } : { back, status: r.status, error: errorCode(r.status) };
});
