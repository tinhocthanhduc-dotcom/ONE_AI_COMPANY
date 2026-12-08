import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { uploadSource } from "../../lib/forms.mjs";

// Register an Excel/CSV source (owner only, enforced by the API). The file comes in a second step.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/sources";
  const body = uploadSource(form);
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/data-sources", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back } : { back, status: r.status, error: errorCode(r.status) };
});
