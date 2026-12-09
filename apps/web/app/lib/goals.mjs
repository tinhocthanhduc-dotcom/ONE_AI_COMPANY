// ONE-079 (ADR-0007 C02): monthly goals and department KPIs. Checked here before anything reaches the API
// (the API is the authority). Goals and targets are set by the owner only.
export const GOAL_KEYS = ["revenue", "gross_profit", "overdue_debt_max"];
export const STATUS = { on_track: "Đạt / đúng hướng", behind: "Chậm", no_target: "Chưa có chỉ tiêu", no_data: "Chỉ đo tháng hiện tại" };
export const SOURCE = { formula: "CEO chia", owner: "Chủ đặt" };
const KPI = /^[a-z][a-z_]{0,29}\.[a-z][a-z0-9_]{0,29}$/;
const MAX = 1_000_000_000_000_000;

// "YYYY-MM" or null.
export function month(raw) {
  if (typeof raw !== "string" || !/^\d{4}-(0[1-9]|1[0-2])$/.test(raw)) return null;
  const y = Number(raw.slice(0, 4));
  return y >= 2000 && y <= 2100 ? raw : null;
}

export function shiftMonth(m, n) {
  const index = Number(m.slice(0, 4)) * 12 + Number(m.slice(5)) - 1 + n;
  return `${Math.floor(index / 12)}-${String((index % 12) + 1).padStart(2, "0")}`;
}

// "9.000.000", "9 000 000", "9,000,000", "9000000" -> 9000000. Separators only between groups of three digits,
// so "1.5" or "1,50" (a decimal) is refused rather than read as 15 (review #184 I3).
export function amount(raw) {
  if (typeof raw !== "string") return null;
  const t = raw.trim();
  if (!/^\d+$/.test(t) && !/^\d{1,3}([.\s,]\d{3})+$/.test(t)) return null;
  const s = t.replace(/[.\s,]/g, "");
  if (!/^\d{1,16}$/.test(s)) return null;
  const n = Number(s);
  return n <= MAX ? n : null;
}

export function vnd(value) {
  return Number.isInteger(value) ? `${value.toLocaleString("vi-VN")} đ` : "—";
}

export function figure(unit, value) {
  if (!Number.isInteger(value)) return "—";
  return unit === "vnd" ? vnd(value) : value.toLocaleString("vi-VN");
}

// op -> (form, m) => [path, body, okCode] or null when the input is invalid.
export const OPS = {
  goal: (f, m) => {
    const key = f.get("key");
    const target = amount(f.get("target_minor"));
    const note = f.get("note") ?? "";
    if (!GOAL_KEYS.includes(key) || target === null || typeof note !== "string" || note.length > 300) return null;
    return [`/org/goals/${m}/goal`, { key, target_minor: target, note: note.trim() }, "goal_set"];
  },
  target: (f, m) => {
    const key = f.get("key");
    const target = amount(f.get("target"));
    return typeof key === "string" && KPI.test(key) && target !== null ? [`/org/goals/${m}/target`, { key, target }, "kpi_target_set"] : null;
  },
  split: (f, m) => [`/org/goals/${m}/split`, {}, "kpi_split"],
};

export function backTo(f) {
  const m = month(f.get("month"));
  return m ? `/goals?month=${m}` : "/goals";
}
