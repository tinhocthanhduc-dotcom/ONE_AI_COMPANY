// ONE-075: plain view data for the home page ("Hôm nay"). Inputs are API JSON; outputs are strings/numbers
// that React renders as text.
import { text } from "./report.mjs";

export const APPROVAL_KINDS = {
  "ceo.subtask": "Việc con CEO đề xuất",
  "outbound.email": "Email gửi khách",
  "outbound.wordpress": "Bài website",
  "outbound.facebook_page": "Bài Facebook",
  "outbound.email_bulk": "Email hàng loạt",
  "outbound.facebook_message": "Trả lời Messenger",
};

export const TASK_STATES = {
  draft: "Nháp", ready: "Đang chờ chạy", running: "Đang chạy", review: "Chờ xem", changes: "Cần sửa",
  blocked: "Bị chặn", failed: "Lỗi", done: "Xong", cancelled: "Đã hủy",
};

const short = (value, max = 120) => {
  const s = text(value).replace(/\s+/g, " ").trim();
  return s.length > max ? `${s.slice(0, max - 1)}…` : s;
};

// One line per pending approval: what kind and a short title from its payload (hidden payloads stay hidden).
export function approvalLine(row) {
  const p = row?.action_payload && typeof row.action_payload === "object" ? row.action_payload : {};
  const kind = APPROVAL_KINDS[row?.action_type] || "Yêu cầu duyệt";
  if (p.hidden) return { kind, title: "Nội dung chỉ admin/owner xem được" };
  const title = short(p.title || p.subject || p.message || p.body || "");
  const to = typeof p.to === "string" ? short(p.to, 60) : "";
  return { kind, title: title || kind, to };
}

// Vietnam date/time for a stored ISO timestamp: "09/12 21:05"; "" when invalid.
export function vnShort(iso) {
  const d = typeof iso === "string" ? new Date(iso) : null;
  if (!d || Number.isNaN(d.getTime())) return "";
  const v = new Date(d.getTime() + 7 * 3600 * 1000).toISOString();
  return `${v.slice(8, 10)}/${v.slice(5, 7)} ${v.slice(11, 16)}`;
}

export function greeting(pending) {
  if (!Number.isInteger(pending) || pending < 0) return "Hôm nay";
  return pending === 0 ? "Hôm nay không có việc nào chờ duyệt" : `Hôm nay có ${pending} việc chờ duyệt`;
}

// Month budget use from the weekly board: percent 0..999 or null.
export function budgetPercent(board) {
  const v = board?.costs?.month_used_percent;
  return Number.isInteger(v) && v >= 0 ? Math.min(v, 999) : null;
}

const WEEKDAYS = ["Chủ nhật", "Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy"];

// "Thứ Tư, 09/12/2026" in Vietnam time.
export function vnDateLine(now = new Date()) {
  const v = new Date(now.getTime() + 7 * 3600 * 1000);
  const iso = v.toISOString();
  return `${WEEKDAYS[v.getUTCDay()]}, ${iso.slice(8, 10)}/${iso.slice(5, 7)}/${iso.slice(0, 4)}`;
}
