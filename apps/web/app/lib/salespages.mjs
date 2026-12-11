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
