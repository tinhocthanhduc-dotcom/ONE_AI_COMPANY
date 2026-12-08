import { apiDelete } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { field, uuid } from "../../lib/forms.mjs";

// Delete a source (owner). The page asks the owner to type XOA so a stray click cannot do it.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/sources";
  const id = uuid(form, "source_id");
  if (!id || field(form, "confirm", 10) !== "XOA") return { back, error: "confirm" };
  const r = await apiDelete(`/org/data-sources/${id}`, token, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back, ok: "deleted" } : { back, status: r.status, error: errorCode(r.status) };
});
