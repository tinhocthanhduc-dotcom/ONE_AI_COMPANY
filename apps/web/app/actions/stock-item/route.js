import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { itemEdit } from "../../lib/stock.mjs";

const FILTERS = new Set(["out", "low", "slow", "below"]);

// ONE-180: one SKU edited on the stock list (admin+): name, stock on hand, cost, selling price.
export const POST = formAction(async ({ form, token, headers }) => {
  const loc = form.get("loc");
  const back = typeof loc === "string" && FILTERS.has(loc) ? `/stock?loc=${loc}` : "/stock";
  const body = itemEdit(form);
  if (!body) return { back, error: "stock_item" };
  if (Object.keys(body).length === 1) return { back, ok: "stock_item_same" };
  const r = await apiPost("/org/stock/items", token, body, { headers: forwardIpHeader(headers) });
  if (r.status === 200) return { back, ok: "stock_item" };
  return { back, status: r.status, error: r.status === 422 ? "stock_item_input" : errorCode(r.status) };
});
