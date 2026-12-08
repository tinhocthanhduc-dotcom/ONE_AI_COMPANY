import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { uuid } from "../../lib/forms.mjs";
import { wordpressBody } from "../../lib/outbound.mjs";

// ONE-046: turn one Marketing draft into a pending WordPress post. Nothing is posted here; an owner
// approves it on the "Chờ duyệt" page.
export const POST = formAction(async ({ form, token, headers }) => {
  const task = uuid(form, "task_id");
  const back = task ? `/tasks/${task}` : "/tasks";
  const body = wordpressBody(form);
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/outbound/wordpress/prepare", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back: "/approvals", ok: "wp_prepared" } : { back, status: r.status, error: errorCode(r.status) };
});
