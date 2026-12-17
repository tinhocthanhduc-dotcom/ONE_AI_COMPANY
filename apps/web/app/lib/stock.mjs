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
export function parseLines(raw, kind) {
  if (typeof raw !== "string") return null;
  const lines = raw.replace(/\r\n?/g, "\n").split("\n").map((l) => l.trim()).filter(Boolean);
  if (!lines.length || lines.length > MAX_LINES + 1) return null;
  const out = [];
  const seen = new Set();
  for (const [i, line] of lines.entries()) {
    const cells = line.split(line.includes("\t") ? "\t" : ";").map((c) => c.trim());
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
