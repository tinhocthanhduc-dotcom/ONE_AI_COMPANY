// ONE-102: Google Ads plans. ONE drafts, the owner approves the spend cap, a person creates the campaign in Google
// Ads by hand. Checked before anything reaches the API (the API is the authority: decide is owner only).
import { field, oneOf, positiveInt, isoDate, uuid } from "./forms.mjs";

export const STATUSES = { draft: "Chờ chủ duyệt", approved: "Đã duyệt, chờ tạo trên Google Ads", rejected: "Không duyệt", running: "Đang chạy", stopped: "Đã dừng" };
const LIMITS = { keywords: [80, 1, 30], headlines: [30, 3, 15], descriptions: [90, 2, 4] };

// One item per line; null when a line is too long or the count is outside the limits (Google's ad limits).
export function lines(raw, kind) {
  const [max, low, high] = LIMITS[kind];
  if (typeof raw !== "string") return null;
  const items = raw.replace(/\r\n?/g, "\n").split("\n").map((l) => l.trim()).filter(Boolean);
  if (items.some((l) => l.length > max) || items.length < low || items.length > high) return null;
  return items;
}

export function landingUrl(raw) {
  if (typeof raw !== "string" || raw.length > 300) return null;
  let u;
  try { u = new URL(raw.trim()); } catch { return null; }
  return u.protocol === "https:" && !u.username && !u.password && !u.port && u.hostname.includes(".") ? raw.trim() : null;
}

function money(f, name) {
  const raw = f.get(name);
  if (typeof raw !== "string") return null;
  const digits = raw.replace(/[.,\s]/g, "");
  if (!/^\d{1,12}$/.test(digits)) return null;
  return Number(digits);
}

export const OPS = {
  create: (f) => {
    const name = field(f, "name", 100);
    const areaRaw = f.get("area");
    const area = areaRaw === null || areaRaw === "" ? "" : field(f, "area", 100);
    const keywords = lines(f.get("keywords"), "keywords");
    const headlines = lines(f.get("headlines"), "headlines");
    const descriptions = lines(f.get("descriptions"), "descriptions");
    const url = landingUrl(f.get("landing_url"));
    const daily = money(f, "daily_budget");
    const days = positiveInt(f, "days", 90);
    if (!name || area === null || !keywords || !headlines || !descriptions || !url || !daily || daily < 10000 || !days) return null;
    return ["/org/ad-plans", { name, area, keywords, headlines, descriptions, landing_url: url, daily_budget_minor: daily, days }, "ad_plan_created"];
  },
  decide: (f) => {
    const id = uuid(f, "plan_id");
    const decision = oneOf(f, "decision", ["approve", "reject"]);
    const raw = f.get("note");
    const note = raw === null || raw === "" ? "" : field(f, "note", 300);
    if (!id || !decision || note === null || (decision === "reject" && !note)) return null;
    return [`/org/ad-plans/${id}/decide`, { decision, note }, "ad_plan_decided"];
  },
  status: (f) => {
    const id = uuid(f, "plan_id");
    const status = oneOf(f, "status", ["running", "stopped"]);
    return id && status ? [`/org/ad-plans/${id}/status`, { status }, "ad_plan_status"] : null;
  },
  spend: (f) => {
    const id = uuid(f, "plan_id");
    const week = isoDate(f.get("week_start"));
    const spend = money(f, "spend");
    const clicksRaw = f.get("clicks");
    const clicks = clicksRaw === null || clicksRaw === "" ? 0 : positiveInt(f, "clicks", 100000000);
    if (!id || !week || new Date(`${week}T00:00:00Z`).getUTCDay() !== 1 || spend === null || clicks === null) return null;
    return [`/org/ad-plans/${id}/spend`, { week_start: week, spend_minor: spend, clicks }, "ad_spend_saved"];
  },
};
