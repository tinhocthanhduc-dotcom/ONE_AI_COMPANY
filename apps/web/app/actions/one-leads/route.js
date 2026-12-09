import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { OPS } from "../../lib/leads.mjs";

// ONE-057 (PR2: op reply -> a pending e-mail, back to Chờ duyệt): every write on ONE's own lead funnel (admin+; owner links a won lead to the ledger). Nothing is sent.
export const POST = formAction(async ({ form, token, headers }) => {
  let back = "/one-leads";
  const op = form.get("op");
  const build = typeof op === "string" && Object.hasOwn(OPS, op) ? OPS[op] : null;
  const request = build ? build(form) : null;
  if (!request) return { back, error: "input" };
  const [path, body, ok] = request;
  const r = await apiPost(path, token, body, { headers: forwardIpHeader(headers) });
  if (op === "reply") back = "/approvals";
  return r.status === 200 || r.status === 201 ? { back, ok } : { back, status: r.status, error: errorCode(r.status) };
});
