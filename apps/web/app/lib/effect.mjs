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
