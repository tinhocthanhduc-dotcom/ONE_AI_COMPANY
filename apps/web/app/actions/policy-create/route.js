import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { DEFAULT_POLICY } from "../../lib/forms.mjs";

export const POST = formAction(async ({ token, headers }) => {
  const back = "/setup";
  const r = await apiPost("/org/policy-versions", token, { document: DEFAULT_POLICY }, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back } : { back, status: r.status, error: errorCode(r.status) };
});
