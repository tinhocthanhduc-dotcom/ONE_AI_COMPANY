// ONE-104: the owner approves, once per closed month, the new customers ONE counted (basis of ONE's fee). Checked
// before anything reaches the API (the API is the authority: owner only, month settled, ids from that month's list).
import { isUuid } from "./api.mjs";

export const MAX_EXCLUDED = 1000;

export function monthRef(value) {
  return typeof value === "string" && /^\d{4}-(0[1-9]|1[0-2])$/.test(value) ? value : null;
}

// {month, excluded_ids, note} or null. Leaving someone out needs a note.
export function approveBody(form) {
  const month = monthRef(form.get("month"));
  const raw = form.getAll("excluded");
  if (!month || raw.length > MAX_EXCLUDED || !raw.every(isUuid)) return null;
  const excluded = [...new Set(raw)];
  const value = form.get("note");
  const note = typeof value === "string" ? value.trim() : "";
  if (note.length > 300 || (excluded.length && !note)) return null;
  return { month, excluded_ids: excluded, note };
}

export function backTo(month) {
  return monthRef(month) ? `/new-customers?month=${month}` : "/new-customers";
}
