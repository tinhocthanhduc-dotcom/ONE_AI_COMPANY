import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { uuid } from "../../lib/forms.mjs";
import { bulkBody } from "../../lib/outbound.mjs";

// ONE-053: one Marketing draft -> a pending bulk e-mail to every consenting person (≤200). Nothing is
// sent here; an owner approves it on the "Chờ duyệt" page.
export const POST = formAction(async ({ form, token, headers }) => {
  const task = uuid(form, "task_id");
  const back = task ? `/tasks/${task}` : "/tasks";
  const body = bulkBody(form);
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/outbound/email-bulk/prepare", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back: "/approvals", ok: "bulk_prepared" } : { back, status: r.status, error: errorCode(r.status) };
});
