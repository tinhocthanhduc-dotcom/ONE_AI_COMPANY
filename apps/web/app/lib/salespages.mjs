// ONE-116: helpers for the Báo giá, Khách cũ mua lại and Đơn hàng pages. Pure functions; the API computes every figure.
import { LOST } from "./revenue.mjs";

export const ORDER_DAYS = [7, 30, 90];

export const FUNNELS = {
  quote: {
    path: "/quotes", title: "Báo giá", process: "quote",
    intro: "Mỗi báo giá là một Việc: nhân viên nhập báo giá, chủ duyệt hoặc quyết giá, nhân viên tự gửi khách, rồi nhắc và gọi chốt. Khách có đơn mới trong dữ liệu đồng bộ thì Việc tự đóng là \"có đơn\".",
    empty: "Không có báo giá nào đang mở. Nhân viên mở báo giá từ \"Việc của tôi\", admin mở ở trang Việc.",
  },
  repurchase: {
    path: "/repurchase", title: "Khách cũ mua lại", process: "repurchase",
    intro: "Hệ thống đoán chu kỳ mua của từng khách từ đơn cũ và mở Việc mời mua lại trước khi đến hạn (mỗi lượt tối đa 10). Nhân viên tự liên hệ; khách có đơn mới thì Việc tự đóng.",
    empty: "Chưa có khách nào đến hạn mua lại.",
  },
};

const int = (v) => (Number.isSafeInteger(v) ? v : 0);

export function days(raw) {
  const n = Number(raw);
  return ORDER_DAYS.includes(n) ? n : 30;
}

// A customer code as typed in the filter box: trimmed, at most 100 characters, no control characters.
export function customerCode(raw) {
  if (typeof raw !== "string") return "";
  return raw.replace(/[\u0000-\u001f\u007f]/g, "").trim().slice(0, 100);
}

export function lostRows(lost) {
  if (!lost || typeof lost !== "object") return [];
  return Object.entries(lost)
    .filter(([, n]) => int(n) > 0)
    .map(([key, n]) => ({ key, label: LOST[key] || key, n: int(n) }));
}

export function rate(v) {
  return Number.isSafeInteger(v) ? `${v}%` : "—";
}

// ONE-128: quotes synced from the sales software (read-only; editing stays in that software).
export const QUOTE_STATUS = {
  draft: "Nháp", sent: "Đã gửi khách", accepted: "Khách đồng ý", rejected: "Khách từ chối", cancelled: "Đã hủy",
};

const ONE_REF = /^ONE-[0-9A-F]{8}$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const str = (v, n) => (typeof v === "string" ? v.slice(0, n) : "");

export function syncedQuoteRows(list) {
  if (!Array.isArray(list)) return [];
  return list.filter((q) => q && typeof q === "object" && UUID.test(String(q.id))).slice(0, 300).map((q) => {
    const o = q.order && typeof q.order === "object" ? q.order : null;
    return {
      id: q.id, number: str(q.number, 40), quoted_at: q.quoted_at, total_minor: int(q.total_minor),
      status: Object.hasOwn(QUOTE_STATUS, q.status) ? QUOTE_STATUS[q.status] : "—",
      customer: str(q.customer, 120), customer_code: str(q.customer_code, 60),
      one_ref: typeof q.one_ref === "string" && ONE_REF.test(q.one_ref) ? q.one_ref : null,
      order: o ? { code: str(o.code, 60), ordered_at: o.ordered_at, total_minor: int(o.total_minor), by_ref: o.matched_by === "ref" } : null,
    };
  });
}

export function quoteStatusSummary(byStatus) {
  if (!byStatus || typeof byStatus !== "object") return "";
  return Object.keys(QUOTE_STATUS).filter((k) => int(byStatus[k]) > 0).map((k) => `${QUOTE_STATUS[k]} ${int(byStatus[k])}`).join(" · ");
}
