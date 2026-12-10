import { figure } from "./goals.mjs";

// ONE-091 (plan O6): ONE's own figures in the morning brief of the ONE organization. [label, value(one)]
export const ONE_ROWS = [
  ["Doanh thu định kỳ tháng (MRR)", (o) => figure("vnd", o.mrr_minor)],
  ["Khách trả phí / dùng miễn phí", (o) => `${figure("count", o.paying)} / ${figure("count", o.free)}`],
  ["Đã thu cho kỳ tháng này", (o) => figure("vnd", o.collected_month)],
  ["Hóa đơn nháp chưa phát hành", (o) => `${figure("count", o.drafts)} (${figure("vnd", o.drafts_minor)})`],
  ["Hóa đơn quá hạn chưa thu", (o) => `${figure("count", o.overdue)} (${figure("vnd", o.overdue_minor)})`],
  ["Lead đang mở / mới quá 24 giờ", (o) => `${figure("count", o.leads_open)} / ${figure("count", o.leads_new_late)}`],
  ["Lead mới 7 ngày / chốt trong tháng", (o) => `${figure("count", o.leads_last_7_days)} / ${figure("count", o.leads_won_month)}`],
];

export function oneRows(one) {
  if (!one || typeof one !== "object") return [];
  return ONE_ROWS.map(([label, value]) => [label, value(one)]);
}
