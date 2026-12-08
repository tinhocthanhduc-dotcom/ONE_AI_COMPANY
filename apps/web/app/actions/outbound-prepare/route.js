import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { uuid } from "../../lib/forms.mjs";
import { prepareBody } from "../../lib/outbound.mjs";

// ONE-042: turn one agent draft into a pending e-mail request. Nothing is sent here; an owner
// approves it on the "Chờ duyệt" page.
export const POST = formAction(async ({ form, token, headers }) => {
  const task = uuid(form, "task_id");
  const back = task ? `/tasks/${task}` : "/tasks";
  const body = prepareBody(form);
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/outbound/prepare", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back: "/approvals", ok: "prepared" } : { back, status: r.status, error: errorCode(r.status) };
});
