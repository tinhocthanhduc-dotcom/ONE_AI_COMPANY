import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { OPS } from "../../lib/ledger.mjs";

// ONE-038: every write on ONE's own ledger (owner). Records only: nothing sends an invoice or moves money.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/ledger";
  const op = form.get("op");
  const build = typeof op === "string" && Object.hasOwn(OPS, op) ? OPS[op] : null;
  const request = build ? build(form) : null;
  if (!request) return { back, error: "input" };
  const [path, body] = request;
  const r = await apiPost(path, token, body, { headers: forwardIpHeader(headers) });
  return r.status === 200 || r.status === 201 ? { back } : { back, status: r.status, error: errorCode(r.status) };
});
