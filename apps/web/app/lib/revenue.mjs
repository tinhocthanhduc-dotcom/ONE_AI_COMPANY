// ONE-095: monthly revenue page helpers. Pure functions; the API computes every figure.
const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;

export const int = (v) => (Number.isSafeInteger(v) ? v : 0);

export function vnd(v) {
  return `${int(v).toLocaleString("vi-VN")} đ`;
}

// "+12%", "-3%", "—" (no previous figure).
export function pct(v) {
  return Number.isSafeInteger(v) ? `${v > 0 ? "+" : ""}${v}%` : "—";
}

// "+1.000.000 đ" / "-2.000.000 đ".
export function signed(v) {
  const n = int(v);
  return `${n > 0 ? "+" : n < 0 ? "-" : ""}${Math.abs(n).toLocaleString("vi-VN")} đ`;
}

export function monthLabel(m) {
  return typeof m === "string" && MONTH.test(m) ? `${m.slice(5)}/${m.slice(0, 4)}` : "—";
}

// Width of a month's bar in whole percent of the highest month (0 when nothing was sold).
export function barWidth(value, max) {
  const v = int(value);
  const m = int(max);
  return m > 0 && v > 0 ? Math.max(1, Math.round((v * 100) / m)) : 0;
}

export function months(body) {
  return Array.isArray(body?.months) ? body.months.filter((r) => typeof r?.month === "string" && MONTH.test(r.month)).slice(-12) : [];
}

export function movers(group) {
  const clean = (list) => (Array.isArray(list) ? list.slice(0, 5).filter((r) => r && typeof r === "object") : []);
  return { up: clean(group?.up), down: clean(group?.down) };
}

export const SUGGESTION_KEYS = ["keep", "grow", "best"];

export function suggestions(next) {
  const list = Array.isArray(next?.suggestions) ? next.suggestions : [];
  return list.filter((s) => SUGGESTION_KEYS.includes(s?.key) && Number.isSafeInteger(s?.target_minor) && s.target_minor > 0);
}
