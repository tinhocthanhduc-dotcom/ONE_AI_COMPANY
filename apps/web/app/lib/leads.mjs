// ONE-057: ONE's own lead funnel, checked before anything reaches the API (the API is the authority).
import { field, oneOf, uuid } from "./forms.mjs";

export const STAGES = { new: "Mới", contacted: "Đã liên hệ", qualified: "Phù hợp", proposal: "Đã gửi đề xuất", won: "Đã chốt", lost: "Không thành" };
export const SOURCES = { website_form: "Form website", referral: "Giới thiệu", event: "Sự kiện", inbound_call: "Gọi đến", outbound_research: "Tự tìm", other: "Khác" };
const MANUAL_SOURCES = Object.keys(SOURCES).filter((s) => s !== "website_form");

function optional(f, name, max) {
  const raw = f.get(name);
  if (raw === null || raw === "") return "";
  return field(f, name, max);
}

function day(f, name) {
  const raw = f.get(name);
  if (raw === null || raw === "") return undefined;
  return typeof raw === "string" && /^\d{4}-\d{2}-\d{2}$/.test(raw) ? raw : null;
}

// op -> (form) => [path, body, okCode] or null when the input is invalid.
export const OPS = {
  lead: (f) => {
    const business = field(f, "business_name", 200);
    const contact = field(f, "contact", 254);
    const source = oneOf(f, "source", MANUAL_SOURCES);
    const name = optional(f, "contact_name", 100);
    const industry = optional(f, "industry", 100);
    const need = optional(f, "need", 1000);
    const next = day(f, "next_action_on");
    if (!business || !contact || !source || name === null || industry === null || need === null || next === null) return null;
    const body = { business_name: business, contact, source, contact_name: name, industry, need };
    if (next) body.next_action_on = next;
    return ["/org/one-leads", body, "lead_added"];
  },
  stage: (f) => {
    const id = uuid(f, "lead_id");
    const stage = oneOf(f, "stage", Object.keys(STAGES).filter((s) => s !== "new"));
    if (!id || !stage) return null;
    const body = { stage };
    if (stage === "lost") {
      const reason = field(f, "lost_reason", 300);
      if (!reason) return null;
      body.lost_reason = reason;
    }
    const customer = f.get("ledger_customer_id");
    if (customer) {
      if (stage !== "won" || !uuid(f, "ledger_customer_id")) return null;
      body.ledger_customer_id = customer;
    }
    return [`/org/one-leads/${id}/stage`, body, "lead_stage"];
  },
  follow: (f) => {
    const id = uuid(f, "lead_id");
    const next = day(f, "next_action_on");
    const note = optional(f, "note", 1000);
    if (!id || next === null || note === null) return null;
    return [`/org/one-leads/${id}/follow-up`, { next_action_on: next || null, note }, "lead_follow_up"];
  },
  erase: (f) => {
    const id = uuid(f, "lead_id");
    return id && f.get("confirm") === "1" ? [`/org/one-leads/${id}/erase`, {}, "lead_erased"] : null;
  },
  consent: (f) => {
    const id = uuid(f, "lead_id");
    return id ? [`/org/one-leads/${id}/consent`, {}, "lead_consent"] : null;
  },
};
