// Validation of web form input before anything reaches the API. Every function returns
// a plain value or null; route handlers turn null into ?error=input.
import { isUuid } from "./api.mjs";

export const AGENT_ROLES = ["research", "ceo", "finance", "auditor"];
// Approval types the web may decide: only those whose whole payload the page shows.
// ONE-025: must match model_catalog.MODEL_KEYS in the API (the API is the authority).
export const MODEL_KEYS = ["fake", "anthropic:claude-haiku-5-5", "anthropic:claude-sonnet-5-5", "openai:gpt-6-luna", "openai:gpt-6.2-sol"];
export const WEB_DECIDABLE = ["ceo.subtask"];

export const ROLE_LABELS = { research: "Research", ceo: "CEO", finance: "Finance", auditor: "Auditor" };

// The first policy version: approvals (CEO subtasks) need one to exist. Content is fixed here.
export const DEFAULT_POLICY = { name: "default", created_via: "web", note: "Mọi task con của CEO và mọi hành động ra ngoài cần người duyệt." };

// Upper bound for one monthly budget entered on the web, in đồng; guards typos.
export const MAX_BUDGET = 1_000_000_000;

export function field(form, name, max = 500) {
  const value = form.get(name);
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed && trimmed.length <= max ? trimmed : null;
}

export function oneOf(form, name, allowed) {
  const value = form.get(name);
  return typeof value === "string" && allowed.includes(value) ? value : null;
}

export function uuid(form, name) {
  const value = form.get(name);
  return isUuid(value) ? value : null;
}

export function positiveInt(form, name, max = Number.MAX_SAFE_INTEGER) {
  const value = form.get(name);
  if (typeof value !== "string" || !/^\d{1,16}$/.test(value.trim())) return null;
  const n = Number(value.trim());
  return n >= 1 && n <= max ? n : null;
}

export function isoDate(value) {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const d = new Date(`${value}T00:00:00Z`);
  return Number.isNaN(d.getTime()) || d.toISOString().slice(0, 10) !== value ? null : value;
}

// Budget periods follow Vietnam time (ONE-006): first day of the current month there.
export function vnMonthStart(now = new Date()) {
  const vn = new Date(now.getTime() + 7 * 3600 * 1000);
  return `${vn.getUTCFullYear()}-${String(vn.getUTCMonth() + 1).padStart(2, "0")}-01`;
}

// "YYYY-MM" → { month, from, to } (whole calendar month), or null when invalid.
export function monthRange(value) {
  if (typeof value !== "string" || !/^\d{4}-(0[1-9]|1[0-2])$/.test(value)) return null;
  const [y, m] = value.split("-").map(Number);
  if (y < 2000 || y > 2100) return null;
  const last = new Date(Date.UTC(y, m, 0)).getUTCDate();
  return { month: value, from: `${value}-01`, to: `${value}-${String(last).padStart(2, "0")}` };
}

export function vnToday(now = new Date()) {
  return new Date(now.getTime() + 7 * 3600 * 1000).toISOString().slice(0, 10);
}

// Task input by agent role (see each agent's parse step in apps/api).
export function taskInput(role, form) {
  if (role === "research") {
    const question = field(form, "question");
    return question ? { question } : null;
  }
  if (role === "ceo") {
    const goal = field(form, "goal");
    return goal ? { goal } : null;
  }
  if (role === "finance" || role === "auditor") {
    const from = isoDate(form.get("from"));
    const to = isoDate(form.get("to"));
    if (!from || !to || from > to) return null;
    const question = form.get("question");
    if (question !== null && (typeof question !== "string" || question.length > 500)) return null;
    return question && question.trim() ? { from, to, question: question.trim() } : { from, to };
  }
  return null;
}

// ONE-033 business profile: same fields and limits as business_profile.ProfileDocument in the API.
export const PROFILE_FIELDS = [
  ["name", "Tên doanh nghiệp", 200], ["industry", "Ngành nghề", 200], ["offerings", "Sản phẩm, dịch vụ chính", 1000],
  ["target_customers", "Khách hàng mục tiêu", 1000], ["region", "Khu vực", 200], ["tone", "Giọng văn", 300], ["notes", "Ghi chú", 2000],
];

// Form → profile document, or null when a field is too long or not text. Empty fields become "".
export function profileDocument(form) {
  const doc = { currency: "VND", timezone: "Asia/Ho_Chi_Minh" };
  for (const [name, , max] of PROFILE_FIELDS) {
    const value = form.get(name);
    if (value === null) { doc[name] = ""; continue; }
    if (typeof value !== "string") return null;
    const trimmed = value.trim();
    if (trimmed.length > max) return null;
    doc[name] = trimmed;
  }
  return doc;
}
