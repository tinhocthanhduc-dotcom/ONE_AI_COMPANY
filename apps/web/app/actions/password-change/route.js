import { apiPost, PASSWORD_PATH } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { passwordChange } from "../../lib/account.mjs";

// ONE-175: the signed-in person changes their own password. The API checks the current one, hashes the new one and
// ends every other session of the person; nothing here is logged or echoed back.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/account";
  const body = passwordChange(form);
  if (!body) return { back, error: "password_new" };
  const r = await apiPost(PASSWORD_PATH, token, body, { headers: forwardIpHeader(headers) });
  if (r.status === 200) return { back, ok: "password_changed" };
  if (r.status === 400) return { back, error: "password_wrong" };
  if (r.status === 429) return { back, error: "password_toomany" };
  if (r.status === 422) return { back, error: "password_new" };
  return { back, status: r.status, error: errorCode(r.status) };
});
