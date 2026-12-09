import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { uuid } from "../../lib/forms.mjs";
import { facebookBody } from "../../lib/outbound.mjs";

// ONE-049: turn one Marketing draft into a pending Facebook Page post. Nothing is posted here; an
// owner approves it on the "Chờ duyệt" page.
export const POST = formAction(async ({ form, token, headers }) => {
  const task = uuid(form, "task_id");
  const back = task ? `/tasks/${task}` : "/tasks";
  const body = facebookBody(form);
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/outbound/facebook/prepare", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back: "/approvals", ok: "fb_prepared" } : { back, status: r.status, error: errorCode(r.status) };
});
