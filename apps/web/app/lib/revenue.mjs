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

// ONE-109: win-back and upsell cases of the month (GET /org/sales-push), in a fixed order with safe numbers.
export const PUSH = { winback: "Gọi lại khách lâu không mua", upsell: "Chào máy in / hợp đồng mực khách lớn" };
export const LOST = { no_need: "Hết nhu cầu", bought_elsewhere: "Mua nơi khác", price: "Chê giá",
  not_reached: "Không liên lạc được", not_needed: "Không cần nữa" };

export function pushRows(body) {
  const all = body && typeof body.processes === "object" && body.processes ? body.processes : {};
  return Object.keys(PUSH).map((key) => {
    const p = all[key] && typeof all[key] === "object" ? all[key] : {};
    const lost = p.lost && typeof p.lost === "object" ? p.lost : {};
    return { key, title: PUSH[key], opened: int(p.opened), open: int(p.open_now), quoted: int(p.quoted),
      ordered: int(p.ordered), money: int(p.money_minor),
      lost: Object.keys(LOST).filter((k) => int(lost[k]) > 0).map((k) => `${LOST[k]} ${int(lost[k])}`).join(", ") };
  });
}

// ONE-205 (ADR-0009 chỗ 2): the management app's P&L of the month, as the app computed it. ONE adds nothing:
// each line is a figure the app sent; a line the app did not send is left out. Costs are shown as they reduce profit.
const PL_LINES = [
  ["revenue_minor", "Doanh thu (chưa VAT)"],
  ["cost_minor", "Giá vốn", true],
  ["gross_minor", "Lãi gộp", false, true],
  ["payroll_minor", "Lương nhân viên", true],
  ["expenses_minor", "Chi phí", true],
  ["other_minor", "Hàng hủy, kiểm kê, điều chỉnh", true],
  ["before_owner_minor", "Lãi trước lương giám đốc", false, true],
  ["owner_salary_minor", "Lương giám đốc", true],
  ["net_minor", "Lãi ròng", false, true],
];

export function plLines(pl) {
  if (!pl || typeof pl !== "object") return [];
  return PL_LINES.filter(([key]) => Number.isSafeInteger(pl[key])).map(([key, label, cost, total]) => ({
    key, label, value: cost ? -pl[key] : pl[key], total: total === true,
  }));
}

export function hasAppPl(rows) {
  return Array.isArray(rows) && rows.some((r) => Number.isSafeInteger(r?.app_gross_minor) || Number.isSafeInteger(r?.app_net_minor));
}

// "—" when the app sent nothing for that month (not 0: an unknown figure is not a zero profit).
export function maybeVnd(v) {
  return Number.isSafeInteger(v) ? vnd(v) : "—";
}
