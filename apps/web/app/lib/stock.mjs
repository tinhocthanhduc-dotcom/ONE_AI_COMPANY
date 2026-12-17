// ONE-170: the shop's own stock book. Lines pasted from Excel are checked here before they reach the API (the API is
// the authority: admin+, up to 500 lines, append-only).
import { isoDate, oneOf } from "./forms.mjs";

export const KINDS = { count: "Kiểm kho (đặt lại số tồn)", receive: "Nhập hàng", adjust: "Điều chỉnh (hỏng, mất, quà tặng…)" };
export const FLAGS = { out: "Hết hàng", low: "Sắp hết", slow: "Bán chậm", ok: "Ổn" };
export const FLAG_CLASS = { out: "state-bad", low: "state-warn", slow: "state-warn", ok: "state-ok" };
const MAX_LINES = 500;

// "1.234,5" / "1,234.5" / "1234" -> number; VN style (dot thousands, comma decimals) when ambiguous.
export function number(raw) {
  let v = String(raw ?? "").trim().replace(/\s|đ|₫|vnd/gi, "");
  if (!v) return null;
  if (/^-?\d{1,3}(\.\d{3})+(,\d+)?$/.test(v)) v = v.replace(/\./g, "").replace(",", ".");
  else if (/^-?\d{1,3}(,\d{3})+(\.\d+)?$/.test(v)) v = v.replace(/,/g, "");
  else v = v.replace(",", ".");
  if (!/^-?\d+(\.\d+)?$/.test(v)) return undefined;
  const n = Number(v);
  return Number.isFinite(n) ? n : undefined;
}

// Lines pasted from Excel: SKU [tab] số lượng [tab] giá vốn (đ, tùy chọn) [tab] tên (tùy chọn). Without a tab, a
// semicolon separates cells (a comma is a decimal mark). A first line whose quantity cell is not a number (header) is skipped.
// ONE-179: typed by hand with spaces ("AO-DEN-M 40 55000 Áo thun đen M"): SKU and quantity are the first two words, then
// the cost if it is a number (not for adjustments), and the rest is the name. A SKU with spaces needs a tab or ";".
function splitLine(line, kind) {
  if (line.includes("\t")) return line.split("\t").map((c) => c.trim());
  if (line.includes(";")) return line.split(";").map((c) => c.trim());
  const words = line.split(/\s+/);
  const [sku = "", quantity = "", ...rest] = words;
  if (kind === "adjust") return [sku, quantity, rest.join(" ")];
  const hasCost = rest.length > 0 && number(rest[0]) !== undefined;
  return hasCost ? [sku, quantity, rest[0], rest.slice(1).join(" ")] : [sku, quantity, "", rest.join(" ")];
}

export function parseLines(raw, kind) {
  if (typeof raw !== "string") return null;
  const lines = raw.replace(/\r\n?/g, "\n").split("\n").map((l) => l.trim()).filter(Boolean);
  if (!lines.length || lines.length > MAX_LINES + 1) return null;
  const out = [];
  const seen = new Set();
  for (const [i, line] of lines.entries()) {
    const cells = splitLine(line, kind);
    const sku = (cells[0] || "").replace(/\s+/g, " ").slice(0, 100);
    const qty = number(cells[1]);
    if (i === 0 && (qty === null || qty === undefined)) continue; // header line
    if (!sku || qty === null || qty === undefined || seen.has(sku)) return null;
    if ((kind === "count" && qty < 0) || (kind === "receive" && qty <= 0) || (kind === "adjust" && qty === 0)) return null;
    const cost = kind === "adjust" ? null : number(cells[2]);
    if (cost === undefined || (cost !== null && (cost < 0 || !Number.isInteger(cost)))) return null;
    seen.add(sku);
    const row = { sku, quantity: qty };
    if (cost !== null) row.unit_cost_minor = cost;
    const name = (cells[kind === "adjust" ? 2 : 3] || "").slice(0, 300);
    if (name) row.name = name;
    out.push(row);
  }
  return out.length && out.length <= MAX_LINES ? out : null;
}

export function stockBatch(form) {
  const kind = oneOf(form, "kind", Object.keys(KINDS));
  const movedOn = isoDate(form.get("moved_on"));
  const rawNote = form.get("note");
  if (rawNote !== null && (typeof rawNote !== "string" || rawNote.length > 300)) return null;
  const lines = kind ? parseLines(form.get("lines"), kind) : null;
  if (!kind || !movedOn || !lines) return null;
  return { kind, moved_on: movedOn, note: (rawNote || "").trim(), lines };
}

export function qty(value) {
  const n = Number(value);
  return Number.isFinite(n) ? n.toLocaleString("vi-VN", { maximumFractionDigits: 3 }) : "—";
}

// ONE-180: one SKU edited on the stock list. The form carries the new values and the ones shown (orig_*); only what
// changed is sent, so a new number writes one count and an unchanged row writes nothing. Money is whole đồng.
// Returns null when a value is not valid, {} when nothing changed.
function money(raw) {
  const n = number(raw);
  if (n === null) return null;
  return n === undefined || n < 0 || !Number.isInteger(n) || n > 1e12 ? undefined : n;
}

export function itemEdit(form) {
  const field = (k) => { const v = form.get(k); return typeof v === "string" ? v : ""; };
  const sku = field("sku").replace(/\s+/g, " ").trim();
  if (!sku || sku.length > 100) return null;
  const isNew = field("new") === "1";
  const body = { sku };
  const name = field("name").replace(/\s+/g, " ").trim();
  if (name.length > 300) return null;
  if (name && (isNew || name !== field("orig_name").trim())) body.name = name;
  const onHand = number(field("on_hand"));
  if (onHand === undefined || (onHand !== null && (onHand < 0 || onHand > 1e9))) return null;
  if (onHand !== null && (isNew || onHand !== number(field("orig_on_hand")))) body.on_hand = onHand;
  const cost = money(field("unit_cost"));
  if (cost === undefined) return null;
  if (cost !== null && (isNew || cost !== money(field("orig_unit_cost")))) body.unit_cost_minor = cost;
  const price = money(field("sale_price"));
  if (price === undefined) return null;
  const origPrice = isNew ? null : money(field("orig_sale_price"));
  if (price !== origPrice && !(price === null && isNew)) body.sale_price_minor = price;
  return body;
}
