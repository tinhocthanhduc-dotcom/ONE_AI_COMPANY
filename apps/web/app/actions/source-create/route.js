import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { facebookSource, messengerSource, googleBusinessSource, googleSource, gscSource, kiotvietSource, postgresSource, sapoSource, uploadSource } from "../../lib/forms.mjs";

// Register a source (owner only, enforced by the API): Excel/CSV (the file comes next), Google Sheets, Search Console, KiotViet, Sapo or a read-only PostgreSQL database.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/sources";
  const kind = form.get("kind");
  const body = kind === "google_sheets" ? googleSource(form) : kind === "gsc" ? gscSource(form)
    : kind === "kiotviet" ? kiotvietSource(form) : kind === "sapo" ? sapoSource(form) : kind === "facebook_page" ? facebookSource(form) : kind === "google_business" ? googleBusinessSource(form) : kind === "facebook_messenger" ? messengerSource(form) : kind === "postgres_ro" ? postgresSource(form) : uploadSource(form);
  if (!body) return { back, error: "input" };
  const r = await apiPost("/org/data-sources", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back } : { back, status: r.status, error: errorCode(r.status) };
});
