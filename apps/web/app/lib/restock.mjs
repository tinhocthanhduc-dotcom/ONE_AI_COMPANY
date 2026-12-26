// ONE-226: purchase proposals ("Nhập hàng"). Reads GET /org/restock and the list on a case; the owner's form sends only
// the quantities, the API keeps the products and the last purchase prices.
import { isUuid } from "./api.mjs";
import { qty } from "./stock.mjs";
import { text } from "./report.mjs";
import { maybeVnd } from "./revenue.mjs";

const list = (v) => (Array.isArray(v) ? v : []);
const QTY = /^\d{1,6}([.,]\d{1,3})?$/;
export const MAX_LINES = 30;

export function lines(raw) {
  return list(raw).filter((l) => isUuid(l?.product_id)).slice(0, MAX_LINES).map((l) => ({
    id: l.product_id, code: text(l.code), label: text(l.label), quantity: Number(l.quantity) || 0,
    free: qty(l.free), incoming: qty(l.incoming), sold: qty(l.sold_30), minLevel: Number(l.min_level) > 0 ? qty(l.min_level) : "",
    daysLeft: Number.isInteger(l.days_left) ? l.days_left : null, cost: maybeVnd(l.unit_cost_minor), total: maybeVnd(l.line_total_minor),
  }));
}

// "còn 3 ngày bán", "hết hàng" or the minimum level when the product has no pace.
export function reason(l) {
  if (l.daysLeft === 0) return "Hết hoặc sắp hết hôm nay";
  if (l.daysLeft !== null) return `Còn đủ bán khoảng ${l.daysLeft} ngày`;
  return l.minLevel ? `Dưới mức tối thiểu ${l.minLevel}` : "";
}

// "3.200.000 đ (chưa gồm 2 mã chưa có giá nhập)"
export function amount(total, unpriced) {
  if (!Number.isSafeInteger(total)) return "—";
  return `${maybeVnd(total)}${unpriced > 0 ? ` (chưa gồm ${unpriced} mã chưa có giá nhập)` : ""}`;
}

export function caseList(raw) {
  if (!raw || typeof raw !== "object" || !Array.isArray(raw.lines)) return null;
  return { approved: raw.kind === "approved", supplier: text(raw.supplier_name) || "Chưa rõ nhà cung cấp", lines: lines(raw.lines),
    total: amount(raw.total_minor, raw.unpriced), debt: Number.isSafeInteger(raw.debt_minor) ? raw.debt_minor : null };
}

// The approved goods on the card of the person who orders (/org/my/cases); no price reaches this page.
export function orderList(raw) {
  if (!raw || typeof raw !== "object" || !Array.isArray(raw.lines) || !raw.lines.length) return null;
  return { supplier: text(raw.supplier_name) || "Chưa rõ nhà cung cấp", note: text(raw.note) || "", lines: lines(raw.lines) };
}

// Form fields q_<product id>; empty or 0 = do not buy this one. null when a quantity is unreadable or nothing is left.
export function approveBody(form) {
  const out = [];
  for (const [name, value] of form.entries()) {
    if (!name.startsWith("q_")) continue;
    const id = name.slice(2);
    const raw = String(value).trim();
    if (!isUuid(id)) return null;
    if (raw === "") continue;
    if (!QTY.test(raw)) return null;
    const quantity = Number(raw.replace(",", "."));
    if (quantity > 100000) return null;
    if (quantity > 0) out.push({ product_id: id, quantity });
  }
  const note = String(form.get("note") ?? "").trim();
  return out.length && out.length <= MAX_LINES && note.length <= 500 ? { lines: out, note } : null;
}

export function pageView(res) {
  const b = res?.status === 200 && res.body && typeof res.body === "object" ? res.body : null;
  if (!b) return null;
  return {
    hasStock: b.has_stock === true, fresh: b.fresh === true,
    cases: list(b.cases).filter((c) => isUuid(c?.id)),
    suppliers: list(b.suppliers).map((s) => ({ key: text(s?.ref), name: text(s?.name) || "Chưa rõ nhà cung cấp", count: Number(s?.count) || 0,
      total: amount(s?.total_minor, s?.unpriced), lines: lines(s?.lines) })),
    coming: list(b.on_the_way), owed: list(b.owed),
    owedTotal: Number.isSafeInteger(b.owed_total_minor) ? b.owed_total_minor : null,
  };
}
