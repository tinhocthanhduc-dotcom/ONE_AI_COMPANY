import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { oneOf, positiveInt, uuid } from "../../lib/forms.mjs";

// Only queueing (→ ready) and cancelling from the web; running/done are the worker's.
export const POST = formAction(async ({ form, token, headers }) => {
  const id = uuid(form, "task_id");
  const back = id ? `/tasks/${id}` : "/tasks";
  const to = oneOf(form, "to", ["ready", "cancelled"]);
  const version = positiveInt(form, "version");
  if (!id || !to || !version) return { back, error: "input" };
  const r = await apiPost(`/org/tasks/${id}/transition`, token, { to, expected_version: version }, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back } : { back, status: r.status, error: errorCode(r.status) };
});
