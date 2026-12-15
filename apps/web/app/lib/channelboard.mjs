// ONE-162: "Số liệu theo kênh": one month per marketing channel (posts, views, inquiries, new customers, first-order
// revenue). The API computes every figure; these helpers only check the month and format what may be missing.

export function monthRef(value) {
  return typeof value === "string" && /^\d{4}-(0[1-9]|1[0-2])$/.test(value) ? value : null;
}

// A count, or "–" when there is no data (no app reported it): a dash is not a zero.
export function count(value) {
  return Number.isInteger(value) && value >= 0 ? value.toLocaleString("vi-VN") : "–";
}

// New customers per 100 inquiries of the same channel, as "25%", or "–". The two groups differ a little (an inquiry of
// last month can buy this month), so this is a rough signal, not a funnel.
export function rate(newCustomers, inquiries) {
  if (!Number.isInteger(newCustomers) || !Number.isInteger(inquiries) || inquiries <= 0) return "–";
  return `${Math.round((newCustomers / inquiries) * 100)}%`;
}

// Channels as the API sent them (at most 30), split into content channels and direct ways customers reach the shop.
export function splitChannels(body) {
  const rows = Array.isArray(body?.channels) ? body.channels.filter((r) => r && typeof r.key === "string").slice(0, 30) : [];
  return { content: rows.filter((r) => r.content === true), direct: rows.filter((r) => r.content !== true) };
}
