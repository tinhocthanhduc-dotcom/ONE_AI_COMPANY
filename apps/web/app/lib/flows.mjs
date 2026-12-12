// Work flows shown as a step bar above each page (UI consistency): where the page sits in the way work moves,
// and the next step. Only steps the menu shows for the role are kept; a flow with fewer than two visible
// steps is not shown. A page belongs to at most one flow (the first that lists it).
import { activeHref } from "./nav.mjs";

export const FLOWS = [
  { key: "sales", title: "Kinh doanh", steps: [["/inquiries", "Khách hỏi"], ["/quotes", "Báo giá"], ["/orders", "Đơn hàng"], ["/contracts", "Hợp đồng"], ["/revenue", "Doanh thu tháng"]] },
  { key: "customers", title: "Khách hàng", steps: [["/repurchase", "Khách cũ mua lại"], ["/support", "Chăm sóc khách"], ["/reviews", "Đánh giá & giới thiệu"]] },
  { key: "marketing", title: "Marketing", steps: [["/prospects", "Tìm khách"], ["/ads", "Quảng cáo"], ["/content-plan", "Lịch nội dung"], ["/outbound", "Chờ gửi"]] },
  { key: "work", title: "Agent làm, chủ duyệt", steps: [["/tasks/new", "Giao việc"], ["/tasks", "Việc đã giao"], ["/approvals", "Chờ duyệt"]] },
];

// The flow of a path for the hrefs the menu shows: { key, title, steps: [{ href, label, current }], next } or null.
export function flowFor(pathname, visible) {
  const shown = new Set(Array.isArray(visible) ? visible : []);
  for (const flow of FLOWS) {
    const steps = flow.steps.filter(([href]) => shown.has(href));
    if (steps.length < 2) continue;
    const current = activeHref(typeof pathname === "string" ? pathname : "", steps.map(([href]) => href));
    if (!current) continue;
    const at = steps.findIndex(([href]) => href === current);
    const out = steps.map(([href, label]) => ({ href, label, current: href === current }));
    return { key: flow.key, title: flow.title, steps: out, next: out[at + 1] || null };
  }
  return null;
}

// Horizontal scroll that centres the current step in an overflowing step list, or null when the list fits
// (nothing to move). Pure so it can be tested; the page itself is never scrolled.
export function centerScroll(viewWidth, contentWidth, itemLeft, itemWidth) {
  const nums = [viewWidth, contentWidth, itemLeft, itemWidth];
  if (!nums.every(Number.isFinite) || contentWidth <= viewWidth) return null;
  const want = itemLeft + itemWidth / 2 - viewWidth / 2;
  return Math.round(Math.min(Math.max(0, want), contentWidth - viewWidth));
}
