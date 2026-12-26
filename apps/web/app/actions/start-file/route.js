import { MAX_UPLOAD_BYTES, apiUpload } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { oneOf, uploadedFile } from "../../lib/forms.mjs";
import { FILES, missingParam } from "../../lib/start.mjs";

// ONE-231: a file as the sales software exports it; the API finds the columns, or names the ones it misses.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/start";
  const entity = oneOf(form, "entity", FILES);
  const bytes = await uploadedFile(form, MAX_UPLOAD_BYTES);
  if (!entity || !bytes) return { back, error: "file" };
  const r = await apiUpload(`/org/start/file/${entity}`, token, bytes, { headers: forwardIpHeader(headers) });
  if (r.status === 201) return { back, ok: "start_file" };
  if (r.status === 422 || r.status === 413) {
    const missing = missingParam(entity, r.body?.detail);
    return missing ? { back: missing, status: r.status, error: "start_columns" } : { back, status: r.status, error: "file" };
  }
  if (r.status === 429) return { back, status: r.status, error: "toomany" };
  return { back, status: r.status, error: r.status === 409 ? "start_source" : errorCode(r.status) };
});
