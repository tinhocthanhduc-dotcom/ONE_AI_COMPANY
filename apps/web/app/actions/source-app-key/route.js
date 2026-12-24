import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { appKey } from "../../lib/forms.mjs";

// ONE-208: one new app key for every source on the same gate (owner only, enforced by the API).
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/sources";
  const body = appKey(form);
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/data-sources/app-key", token, body, { headers: forwardIpHeader(headers) });
  if (r.status !== 200) return { back, status: r.status, error: errorCode(r.status) };
  return { back, ok: r.body?.queued === r.body?.sources ? "app_key" : "app_key_partial" };
});
