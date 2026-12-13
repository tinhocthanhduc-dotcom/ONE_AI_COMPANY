import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { appAction } from "../../lib/apps.mjs";

// ONE-114: the owner revokes a department app (final) or (ONE-121) changes its scopes. Connecting one goes through /downloads/app-key, which
// answers the new key once.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/apps";
  const request = form.get("op") === "revoke" || form.get("op") === "scopes" || form.get("op") === "customer_source"
    ? appAction(form) : null;
  if (!request) return { back, error: "input" };
  const [path, body, ok] = request;
  const r = await apiPost(path, token, body, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back, ok } : { back, status: r.status, error: errorCode(r.status) };
});
