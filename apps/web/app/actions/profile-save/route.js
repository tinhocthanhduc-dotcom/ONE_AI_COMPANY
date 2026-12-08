import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { profileDocument } from "../../lib/forms.mjs";

// Save a new version of the business profile (owner only, enforced and audited by the API).
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/profile";
  const document = profileDocument(form);
  if (!document) return { back, error: "input" };
  const r = await apiPost("/org/business-profile", token, { document }, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back } : { back, status: r.status, error: errorCode(r.status) };
});
