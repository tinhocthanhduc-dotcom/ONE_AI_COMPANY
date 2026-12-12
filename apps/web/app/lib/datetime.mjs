// ONE-136: one way to show times on every page: Vietnam time, short form ("14:05 12/12/26" or "12/12/2026").
// Accepts an ISO string or a Date; anything else, or an invalid date, gives "" so callers can fall back.
const TZ = "Asia/Ho_Chi_Minh";

function toDate(value) {
  if (!(typeof value === "string" && value) && !(value instanceof Date)) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function vnDateTime(value) {
  const d = toDate(value);
  return d ? d.toLocaleString("vi-VN", { timeZone: TZ, dateStyle: "short", timeStyle: "short" }) : "";
}

export function vnDate(value) {
  const d = toDate(value);
  return d ? d.toLocaleDateString("vi-VN", { timeZone: TZ }) : "";
}
