import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { briefAction } from "../../lib/apps.mjs";

// ONE-121: admin+ drafts, sends or cancels work handed to a department app.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/app-work";
  const request = briefAction(form);
  if (!request) return { back, error: "input" };
  const [path, body, ok] = request;
  const r = await apiPost(path, token, body, { headers: forwardIpHeader(headers) });
  return r.status === 200 || r.status === 201 ? { back, ok } : { back, status: r.status, error: errorCode(r.status) };
});
