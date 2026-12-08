import { MAX_UPLOAD_BYTES, apiUpload } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { uploadedFile, uuid } from "../../lib/forms.mjs";

// Send the owner's Excel/CSV file to the API, which checks it and queues a sync.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/sources";
  const id = uuid(form, "source_id");
  const bytes = await uploadedFile(form, MAX_UPLOAD_BYTES);
  if (!id || !bytes) return { back, error: "file" };
  const r = await apiUpload(`/org/data-sources/${id}/upload`, token, bytes, { headers: forwardIpHeader(headers) });
  if (r.status === 201) return { back, ok: "uploaded" };
  if (r.status === 422 || r.status === 413) return { back, status: r.status, error: "file" };
  if (r.status === 429) return { back, status: r.status, error: "toomany" };
  return { back, status: r.status, error: errorCode(r.status) };
});
