import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { accountAction, personTarget, profile } from "../../lib/staff.mjs";

// ONE-081: admin sets a member's department, skills and capacity.
// ONE-120: the owner sets each person's target.
// ONE-106: the owner adds, locks/unlocks and resets staff accounts; admin+ gives open cases that have nobody.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/staff";
  const action = form.get("action");
  let request;
  if (action === null || action === "profile") {
    request = profile(form);
    if (!request) return { back, error: "input" };
  } else if (action === "target" || action === "target_reset") {
    // ONE-120: the owner sets a person's monthly target, or gives it back to the CEO split.
    request = personTarget(form);
    if (!request) return { back, error: "input" };
  } else {
    request = accountAction(form);
    if (request[0] === null) return { back, error: request[1] };
  }
  const [path, body, ok] = request;
  const r = await apiPost(path, token, body, { headers: forwardIpHeader(headers) });
  if (r.status === 200 || r.status === 201) return { back, ok };
  // 409 on "add" is an e-mail already used; on "password" a person who also belongs to another organization.
  if (r.status === 409 && action === "add") return { back, error: "staff_email" };
  if (r.status === 409 && action === "password") return { back, error: "staff_shared" };
  if (r.status === 429) return { back, error: "staff_toomany" };
  if (r.status === 409 && (action === null || action === "profile")) return { back, error: "staff_seller_taken" };
  return { back, status: r.status, error: errorCode(r.status) };
});
