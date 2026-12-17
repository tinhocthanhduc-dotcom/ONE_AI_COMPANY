import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { stockBatch } from "../../lib/stock.mjs";

// ONE-170: a stock count, goods received or adjustments, pasted from Excel (admin+). Rows are never edited.
export const POST = formAction(async ({ form, token, headers }) => {
  const back = "/stock";
  const body = stockBatch(form);
  if (!body) return { back, error: "stock_lines" };
  const r = await apiPost("/org/stock/moves", token, body, { headers: forwardIpHeader(headers) });
  return r.status === 201 ? { back, ok: `stock_${body.kind}` } : { back, status: r.status, error: errorCode(r.status) };
});
