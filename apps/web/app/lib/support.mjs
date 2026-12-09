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
