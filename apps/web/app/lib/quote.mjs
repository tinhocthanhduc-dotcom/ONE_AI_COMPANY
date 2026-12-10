// ONE-086 (ADR-0007 C06 PR2): quote lines entered on a quote case ("Báo giá → chốt đơn"). Checked here before
// anything reaches the API, which prices the lines against the synced catalogue and routes the quote to the owner.
import { amount, vnd } from "./goals.mjs";

export const QUOTE_ROWS = 5; // rows shown on the form (the API takes up to 20)
const CODE = /^[^\s<>"'`]{1,100}$/;
const QTY = /^\d{1,6}([.,]\d{1,3})?$/;

export const FLAGS = {
  below_margin: "Lãi gộp dưới mức tối thiểu",
  below_list: "Dưới giá niêm yết",
  no_cost: "Chưa có giá vốn",
  no_list_price: "Chưa có giá niêm yết",
  new_customer_limit: "Khách mới, vượt hạn mức",
  short_stock: "Tồn kho không đủ",
};

// form rows code_N, qty_N, price_N (N = 1..QUOTE_ROWS) -> [{code, quantity, unit_price_minor}] or null.
export function quoteLines(f) {
  const lines = [];
  for (let n = 1; n <= QUOTE_ROWS; n += 1) {
    const code = String(f.get(`code_${n}`) ?? "").trim();
    const qty = String(f.get(`qty_${n}`) ?? "").trim();
    const price = String(f.get(`price_${n}`) ?? "").trim();
    if (!code && !qty && !price) continue;
    if (!CODE.test(code) || !QTY.test(qty)) return null;
    const quantity = Number(qty.replace(",", "."));
    const unit = amount(price);
    if (!(quantity > 0 && quantity <= 100000) || unit === null) return null;
    lines.push({ code, quantity, unit_price_minor: unit });
  }
  return lines.length ? lines : null;
}

export function quoteBody(f) {
  const lines = quoteLines(f);
  if (!lines) return null;
  const note = String(f.get("note") ?? "").trim();
  if (note.length > 500) return null;
  return { lines, note };
}

// A new quote case for oneself: title, optional customer code from the business's software.
export function openQuoteBody(f) {
  const title = String(f.get("title") ?? "").trim();
  const code = String(f.get("customer_code") ?? "").trim();
  const note = String(f.get("note") ?? "").trim();
  if (!title || title.length > 200 || note.length > 1000 || (code && !CODE.test(code))) return null;
  const body = { process: "quote", title, note };
  if (code) body.customer_code = code;
  return body;
}

export function money(value) {
  return Number.isSafeInteger(value) ? vnd(value) : "—";
}
