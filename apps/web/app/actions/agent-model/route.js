import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { MODEL_KEYS, oneOf, uuid } from "../../lib/forms.mjs";

// Owner only (enforced by the API): a real model spends money once the worker is switched on.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/agents";
  const id = uuid(form, "agent_id");
  const modelKey = oneOf(form, "model_key", MODEL_KEYS);
  if (!id || !modelKey) return { back, error: "input" };
  const r = await apiPost(`/org/agents/${id}/model`, token, { model_key: modelKey }, { headers: forwardIpHeader(headers) });
  return r.status === 200 ? { back } : { back, status: r.status, error: errorCode(r.status) };
});
