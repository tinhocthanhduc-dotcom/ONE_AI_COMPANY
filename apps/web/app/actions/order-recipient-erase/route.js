import { apiDelete } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { field, uuid } from "../../lib/forms.mjs";

// ONE-167: the owner erases the recipient of one order (enforced and audited by the API). Typing XOA guards a stray click.
export const POST = formAction(async ({ form, token, headers }) => {
  const id = uuid(form, "order_id");
  if (!id) return { back: "/orders", error: "input" };
  const back = `/orders/${id}`;
  if (field(form, "confirm", 10) !== "XOA") return { back, error: "confirm" };
  const r = await apiDelete(`/org/orders/${id}/recipient`, token, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back, ok: "erased" } : { back, status: r.status, error: errorCode(r.status) };
});
