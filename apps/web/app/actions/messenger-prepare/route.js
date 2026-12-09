import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { uuid } from "../../lib/forms.mjs";
import { messengerBody } from "../../lib/outbound.mjs";

// ONE-066: turn one Customer Care chat draft into a pending Messenger reply. Nothing is sent here; an
// owner approves it on the "Chờ duyệt" page, inside the customer's 24-hour window.
export const POST = formAction(async ({ form, token, headers }) => {
  const task = uuid(form, "task_id");
  const back = task ? `/tasks/${task}` : "/tasks";
  const body = messengerBody(form);
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/outbound/messenger/prepare", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back: "/approvals", ok: "messenger_prepared" } : { back, status: r.status, error: errorCode(r.status) };
});
