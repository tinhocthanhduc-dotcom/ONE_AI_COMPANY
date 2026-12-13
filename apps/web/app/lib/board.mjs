// ONE-056: weekly executive board helpers (pure, tested).
export const FLAG_LABELS = {
  check_mismatch: "Số liệu không khớp nguồn",
  budget_inconsistent: "Sổ ngân sách AI lệch",
  complaints_overdue: "Khiếu nại quá hạn",
  approvals_expired: "Yêu cầu duyệt hết hạn",
  outbound_problem: "Gửi ra ngoài lỗi/chưa rõ",
  low_reviews_unanswered: "Đánh giá thấp chưa trả lời",
  revenue_drop: "Doanh thu giảm mạnh",
  receivables_overdue: "Công nợ quá hạn",
  budget_high: "Ngân sách AI trên 80%",
  sources_failing: "Nguồn dữ liệu lỗi/cũ",
  tickets_overdue: "Tin khách quá hạn",
  agent_runs_failed: "Agent chạy lỗi",
  approvals_waiting: "Việc chờ duyệt",
  stock_out: "Hết/âm kho",
  service_open_long: "Phiếu dịch vụ mở quá 7 ngày",
};

export const CHECK_LABELS = {
  "sales.revenue_minor": "Doanh thu (đếm lại từ đơn)",
  "sales.orders": "Số đơn (đếm lại từ đơn)",
  "approvals.pending": "Việc chờ duyệt (đếm trực tiếp)",
  "budget.consistency": "Ngân sách khớp phần giữ chỗ",
  "sales.lines_vs_orders": "Dòng hàng khớp tổng đơn",
};

// "2026-11-30" or "" (default week); null when invalid.
export function weekParam(value) {
  if (value === undefined || value === null || value === "") return "";
  return typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : null;
}

export function change(percent) {
  if (!Number.isInteger(percent)) return "—";
  return percent > 0 ? `+${percent}%` : `${percent}%`;
}

export function count(value) {
  return Number.isInteger(value) && value >= 0 ? value.toLocaleString("vi-VN") : "—";
}
