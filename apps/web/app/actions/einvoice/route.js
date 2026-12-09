import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { OPS } from "../../lib/einvoice.mjs";

// ONE-058: buyer details and the e-invoice number recorded after issuing elsewhere (owner). Nothing is sent.
export const POST = formAction(async ({ form, token }) => {
  const back = "/einvoice";
  const op = form.get("op");
  const build = typeof op === "string" && Object.hasOwn(OPS, op) ? OPS[op] : null;
  const request = build ? build(form) : null;
  if (!request) return { back, error: "input" };
  const [path, body, ok] = request;
  const r = await apiPost(path, token, body);
  return r.status === 200 || r.status === 201 ? { back, ok } : { back, status: r.status, error: errorCode(r.status) };
});
