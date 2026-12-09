// ONE-050 (ADR-0006 D5): monthly content calendar forms and labels. The API builds the plan and
// computes every result; this file only checks form input and names things.
import { isUuid } from "./api.mjs";

export const MAX_TOPIC = 300;
export const MAX_KEYWORD = 200;
const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;
const DAY = /^\d{4}-\d{2}-\d{2}$/;
const CONTROLS = /[\u0000-\u001f\u007f-\u009f\u2028\u2029]/;

export const CHANNEL_LABELS = { wordpress: "Website", facebook_page: "Facebook" };
export const STATE_LABELS = {
  planned: "chưa soạn",
  skipped: "bỏ qua",
  awaiting_approval: "chờ chủ duyệt",
  approved: "đã duyệt, chờ đăng",
  sent: "đã đăng",
  failed: "đăng lỗi",
  needs_reconciliation: "cần đối soát",
  rejected: "chủ từ chối",
  expired: "hết hạn duyệt",
};

export function validMonth(value) {
  return typeof value === "string" && MONTH.test(value);
}

// "YYYY-MM" of a Date in Vietnam time, shifted by `offset` months.
export function vnMonth(now = new Date(), offset = 0) {
  const vn = new Date(now.getTime() + 7 * 3600 * 1000);
  const d = new Date(Date.UTC(vn.getUTCFullYear(), vn.getUTCMonth() + offset, 1));
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
}

function count(form, key, max) {
  const raw = form.get(key);
  if (typeof raw !== "string" || !/^\d{1,2}$/.test(raw)) return null;
  const n = Number(raw);
  return n <= max ? n : null;
}

export function planBody(form) {
  const month = form.get("month");
  const web = count(form, "web_per_week", 7);
  const fb = count(form, "facebook_per_week", 14);
  if (!validMonth(month) || web === null || fb === null || web + fb === 0) return null;
  return { month, web_per_week: web, facebook_per_week: fb };
}

// One item change: any of day, topic, keyword, status. Empty keyword clears it.
export function itemBody(form) {
  const id = form.get("item_id");
  if (!isUuid(id)) return null;
  const body = {};
  const day = form.get("planned_on");
  if (typeof day === "string" && day !== "") {
    if (!DAY.test(day)) return null;
    body.planned_on = day;
  }
  const topic = form.get("topic");
  if (typeof topic === "string" && topic !== "") {
    if (topic.length > MAX_TOPIC || CONTROLS.test(topic) || !topic.trim()) return null;
    body.topic = topic.trim();
  }
  const keyword = form.get("keyword");
  if (typeof keyword === "string") {
    if (keyword.length > MAX_KEYWORD || CONTROLS.test(keyword)) return null;
    body.keyword = keyword.trim();
  }
  const status = form.get("status");
  if (typeof status === "string" && status !== "") {
    if (status !== "planned" && status !== "skipped") return null;
    body.status = status;
  }
  return Object.keys(body).length ? { id, body } : null;
}

// Items a post of this channel may fill: planned, nothing prepared yet (or the last one failed or was refused).
export function openItems(items, channel) {
  const open = new Set(["planned", "failed", "rejected", "expired"]);
  return (Array.isArray(items) ? items : []).filter((i) => i?.channel === channel && i?.status === "planned" && open.has(i?.state) && isUuid(i?.id));
}
