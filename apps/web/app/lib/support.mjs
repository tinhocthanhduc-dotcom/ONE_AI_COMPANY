// ONE-054: support inbox and answer templates, checked before anything reaches the API (the API is the authority).
import { field, oneOf, uuid } from "./forms.mjs";

export const CHANNELS = { zalo: "Zalo", facebook: "Facebook", email: "Email", phone: "Điện thoại", in_person: "Tại cửa hàng", website: "Website", other: "Khác" };
export const CATEGORIES = { price: "Hỏi giá", order: "Đặt hàng", technical: "Kỹ thuật", complaint: "Khiếu nại", warranty: "Bảo hành", other: "Khác" };
export const PRIORITIES = { high: "Cao", normal: "Thường", low: "Thấp" };

function optional(f, name, max) {
  const raw = f.get(name);
  if (raw === null || raw === "") return "";
  return field(f, name, max);
}

// "2026-12-09T09:30" typed in Vietnam time -> ISO with +07:00, or null.
function vnTime(raw) {
  return typeof raw === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(raw) ? `${raw}:00+07:00` : null;
}

// op -> (form) => [path, body, okCode] or null when the input is invalid.
export const OPS = {
  ticket: (f) => {
    const channel = oneOf(f, "channel", Object.keys(CHANNELS));
    const message = field(f, "message", 2000);
    const label = optional(f, "customer_label", 100);
    if (!channel || !message || label === null) return null;
    const body = { channel, message, customer_label: label };
    const category = f.get("category");
    if (category) {
      if (!Object.hasOwn(CATEGORIES, category)) return null;
      body.category = category;
    }
    const received = f.get("received_at");
    if (received) {
      const iso = vnTime(received);
      if (!iso) return null;
      body.received_at = iso;
    }
    return ["/org/support/tickets", body, "support_ticket_added"];
  },
  answer: (f) => {
    const id = uuid(f, "ticket_id");
    const reply = optional(f, "reply", 2000);
    return id && reply !== null ? [`/org/support/tickets/${id}/answer`, { reply }, "support_answered"] : null;
  },
  close: (f) => {
    const id = uuid(f, "ticket_id");
    return id ? [`/org/support/tickets/${id}/close`, {}, "support_closed"] : null;
  },
  template: (f) => {
    const topic = field(f, "topic", 80);
    const question = field(f, "question", 300);
    const answer = field(f, "answer", 1500);
    return topic && question && answer ? ["/org/support/templates", { topic, question, answer }, "support_template_added"] : null;
  },
  // ONE-160: the owner approves the public reply to a Google review a connected app sent; the app posts it.
  review_reply: (f) => {
    const id = uuid(f, "review_id");
    const body = field(f, "body", 4000);
    return id && body ? [`/org/support/reviews/${id}/reply`, { body }, "review_reply_queued"] : null;
  },
  review_reply_cancel: (f) => {
    const id = uuid(f, "review_id");
    return id ? [`/org/support/reviews/${id}/reply/cancel`, {}, "review_reply_cancelled"] : null;
  },
  retire: (f) => {
    const id = uuid(f, "template_id");
    return id ? [`/org/support/templates/${id}/retire`, {}, "support_template_retired"] : null;
  },
};

export function minutes(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) return "chưa có";
  if (value < 60) return `${Math.round(value)} phút`;
  if (value < 2880) return `${Math.round(value / 60)} giờ`;
  return `${Math.round(value / 1440)} ngày`;
}

// ONE-160: state of the reply the owner approved for a review the marketing app sent.
export const REPLY_STATES = { queued: "Đã duyệt, chờ app đăng", claimed: "App đang đăng", posted: "Đã đăng", failed: "App đăng không được", cancelled: "Đã lấy lại" };
export const REPLY_ERRORS = { quota: "Google từ chối do hạn mức", not_found: "Đánh giá không còn trên Google", already_replied: "Đánh giá đã có câu trả lời khác trên Google, app không ghi đè", auth: "App mất quyền Google, kết nối lại ở app Marketing", taken_back: "Chủ đã lấy lại (app không báo kết quả)" };

export function replyNote(reply) {
  if (!reply || typeof reply !== "object" || !Object.hasOwn(REPLY_STATES, reply.status)) return "";
  const base = REPLY_STATES[reply.status];
  if (reply.status !== "failed") return base;
  const why = typeof reply.error === "string" && Object.hasOwn(REPLY_ERRORS, reply.error) ? REPLY_ERRORS[reply.error] : reply.error;
  return why ? `${base}: ${why}` : base;
}
