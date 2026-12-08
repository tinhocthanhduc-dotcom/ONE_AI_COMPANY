import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { uuid } from "../../lib/forms.mjs";

// "Sync now" (admin or owner; the API limits it to one open run and 6 per hour).
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/sources";
  const id = uuid(form, "source_id");
  if (!id) return { back, error: "input" };
  const r = await apiPost(`/org/data-sources/${id}/sync`, token, {}, { headers: forwardIpHeader(headers) });
  if (r.status === 201) return { back, ok: "queued" };
  if (r.status === 429) return { back, status: r.status, error: "toomany" };
  return { back, status: r.status, error: errorCode(r.status) };
});
