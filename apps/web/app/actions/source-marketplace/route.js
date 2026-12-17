import { MAX_UPLOAD_BYTES, apiGet, apiPost, apiUpload } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { marketplaceSource, marketplaceSourceId, uploadedFile } from "../../lib/forms.mjs";

// ONE-166: one step for a shop that sells on Shopee / TikTok Shop: the order file exported from Seller Center goes up
// as it is. The first upload makes the source (owner only, enforced by the API); later uploads reuse it.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/sources";
  const body = marketplaceSource(form);
  const bytes = await uploadedFile(form, MAX_UPLOAD_BYTES);
  if (!body || !bytes) return { back, error: "file" };
  const list = await apiGet("/org/data-sources", token);
  if (list.status !== 200) return { back, status: list.status, error: errorCode(list.status) };
  let id = marketplaceSourceId(list.body, body.config.template);
  if (!id) {
    const made = await apiPost("/org/data-sources", token, body, { headers: forwardIpHeader(headers) });
    if (made.status !== 201) return { back, status: made.status, error: errorCode(made.status) };
    id = made.body?.id;
  }
  const r = await apiUpload(`/org/data-sources/${id}/upload`, token, bytes, { headers: forwardIpHeader(headers) });
  if (r.status === 201) return { back, ok: "uploaded" };
  if (r.status === 422 || r.status === 413) return { back, status: r.status, error: "file" };
  if (r.status === 429) return { back, status: r.status, error: "toomany" };
  return { back, status: r.status, error: errorCode(r.status) };
});
