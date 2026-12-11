import { apiDelete } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { field } from "../../lib/forms.mjs";

// ONE-118: stop reading the website's inquiry feed (owner). Typing XOA guards against a stray click.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/channels";
  if (field(form, "confirm", 10) !== "XOA") return { back, error: "confirm" };
  const r = await apiDelete("/org/channels/web-form", token, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back, ok: "web_form_deleted" } : { back, status: r.status, error: errorCode(r.status) };
});
