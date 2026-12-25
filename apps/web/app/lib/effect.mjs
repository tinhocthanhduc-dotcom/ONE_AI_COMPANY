// ONE-155: "Hiệu quả ONE" page helpers: the control-group share the owner sets, and the figures the API computed.
// The API is the authority (owner only, 0–20); this only refuses obviously wrong input before sending.
export const MAX_PCT = 20;

export function monthRef(value) {
  return typeof value === "string" && /^\d{4}-(0[1-9]|1[0-2])$/.test(value) ? value : null;
}

export function pctBody(form) {
  const raw = form.get("holdout_pct");
  if (typeof raw !== "string" || !/^\d{1,2}$/.test(raw.trim())) return null;
  const value = Number(raw.trim());
  return value >= 0 && value <= MAX_PCT ? { holdout_pct: value } : null;
}

export function backTo(month) {
  return monthRef(month) ? `/effect?month=${month}` : "/effect";
}

// Share as "62%", or "–" when there is nothing to divide.
export function percent(rate) {
  return typeof rate === "number" && Number.isFinite(rate) ? `${Math.round(rate * 100)}%` : "–";
}

// ONE-224: rows of the "Theo tuần" table from GET /org/effect/weeks; null = no figure (never shown as 0).
const whole = (v) => (Number.isInteger(v) ? v : null);
const dayMonth = (v) => (typeof v === "string" && /^\d{4}-\d{2}-\d{2}$/.test(v) ? `${v.slice(8)}/${v.slice(5, 7)}` : "");

export function weekRows(data) {
  return (Array.isArray(data?.weeks) ? data.weeks : []).filter((w) => dayMonth(w?.from) && dayMonth(w?.to)).map((w) => ({
    from: w.from, label: `${dayMonth(w.from)}–${dayMonth(w.to)}`, old: whole(w.old_extra_minor), fresh: whole(w.new_orders_minor) ?? 0,
    ai: whole(w.ai_cost_minor) ?? 0, net: whole(w.net_minor), collected: whole(w.collected?.money_minor) ?? 0,
    minutes: whole(w.owner_minutes) ?? 0,
  }));
}

// Sentences the API wrote into the Monday brief; [] on other days and in briefs stored before ONE-224.
export function weekLines(week) {
  return Array.isArray(week?.lines) ? week.lines.filter((l) => typeof l === "string" && l.trim()).slice(0, 4) : [];
}
