// ONE-050 (ADR-0006 D5): monthly content calendar forms and labels. The API builds the plan and
// computes every result; this file only checks form input and names things.
import { isUuid } from "./api.mjs";

export const MAX_TOPIC = 300;
export const MAX_KEYWORD = 200;
export const MAX_PRODUCT = 200;
export const MAX_MESSAGE = 500;
export const MAX_CTA = 200;
// ONE-159: Zalo OA posts the owner marks as the month's broadcasts (the API caps them too).
export const MAX_BROADCASTS = 4;
export const PLATFORMS = { tiktok: "TikTok", reels: "Reels", shorts: "Shorts", facebook: "Facebook" };
const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;
const DAY = /^\d{4}-\d{2}-\d{2}$/;
const CONTROLS = /[\u0000-\u001f\u007f-\u009f\u2028\u2029]/;

export const CHANNEL_LABELS = { wordpress: "Website", facebook_page: "Facebook", video: "Video ngắn", zalo_oa: "Zalo OA", google_business: "Google Business" };
// ONE-214: channels the owner can fill to one post a day.
export const DAILY_CHANNELS = ["zalo_oa", "google_business"];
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
  in_app: "app Marketing đã nhận",
  posted: "app Marketing đã đăng",
};

// ONE-190: the public link of a post the app reported; only a plain https link is shown (the API checks it too).
export function postLink(url) {
  return typeof url === "string" && url.length <= 500 && /^https:\/\/[^\s<>"]+$/.test(url) ? url : null;
}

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
  // ONE-156: videos per week; an old form without the field plans none.
  const video = form.get("video_per_week") === null ? 0 : count(form, "video_per_week", 7);
  // ONE-159: Zalo OA posts per week and broadcasts in the month; sent only when the form has the fields.
  const hasOa = form.get("oa_per_week") !== null;
  const oa = hasOa ? count(form, "oa_per_week", 7) : 0;
  const broadcasts = form.get("oa_broadcasts") === null ? 0 : count(form, "oa_broadcasts", MAX_BROADCASTS);
  if (!validMonth(month) || web === null || fb === null || video === null || oa === null || broadcasts === null) return null;
  // ONE-214: Google Business posts per week; sent only when the form has the field.
  const hasGoogle = form.get("google_per_week") !== null;
  const google = hasGoogle ? count(form, "google_per_week", 7) : 0;
  if (google === null) return null;
  if (web + fb + video + oa + google === 0 || (broadcasts > 0 && oa === 0)) return null;
  const body = { month, web_per_week: web, facebook_per_week: fb, video_per_week: video };
  if (hasOa) Object.assign(body, { oa_per_week: oa, oa_broadcasts: broadcasts });
  if (hasGoogle) body.google_per_week = google;
  return body;
}

// ONE-214: "one post a day" for the ticked channels of one month.
export function fillBody(form) {
  const month = form.get("month");
  const channels = DAILY_CHANNELS.filter((c) => form.getAll("channels").includes(c));
  return validMonth(month) && channels.length ? { month, channels } : null;
}

// Days of `month` after today (Vietnam) without an item of `channel`: what "one post a day" would add.
export function emptyDays(items, channel, month, now = new Date()) {
  if (!validMonth(month)) return 0;
  const taken = new Set((Array.isArray(items) ? items : []).filter((i) => i?.channel === channel).map((i) => i.planned_on));
  const today = new Date(now.getTime() + 7 * 3600 * 1000).toISOString().slice(0, 10);
  const [y, m] = month.split("-").map(Number);
  let n = 0;
  for (let d = 1; d <= new Date(Date.UTC(y, m, 0)).getUTCDate(); d += 1) {
    const day = `${month}-${String(d).padStart(2, "0")}`;
    if (day > today && !taken.has(day)) n += 1;
  }
  return n;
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
  // ONE-214: a Google Business row (google=1) sends the texts only.
  const googleRow = form.get("google") === "1";
  // ONE-156: video fields, sent only by a video row's form (marked with video=1); ONE-159: a Zalo OA row (oa=1) sends
  // the same texts, no platforms, and whether the post is a broadcast (an unticked box sends nothing, so false).
  const oaRow = form.get("oa") === "1";
  if (oaRow) body.broadcast = form.get("broadcast") === "1";
  if (form.get("video") === "1" || oaRow || googleRow) {
    for (const [key, max, required] of [["product", MAX_PRODUCT, false], ["key_message", MAX_MESSAGE, true], ["cta", MAX_CTA, false]]) {
      const value = form.get(key);
      if (typeof value !== "string") continue;
      if (value.length > max || CONTROLS.test(value) || (required && !value.trim())) return null;
      body[key] = value.trim();
    }
  }
  if (form.get("video") === "1" && !oaRow && !googleRow) {
    const platforms = [...new Set(form.getAll("platforms"))];
    if (!platforms.length || platforms.some((p) => !Object.hasOwn(PLATFORMS, p))) return null;
    body.platforms = platforms;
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

// ONE-191: the app's last daily totals of an item, e.g. "120 lượt xem · 4 cảm xúc (19/12)"; null when none.
const STAT_VI = [["views", "lượt xem"], ["reactions", "cảm xúc"], ["comments", "bình luận"], ["shares", "chia sẻ"], ["clicks", "lượt bấm"]];
export function statsText(s) {
  if (!s || typeof s !== "object") return null;
  const parts = STAT_VI.filter(([k]) => Number.isInteger(s[k]) && s[k] >= 0).map(([k, label]) => `${s[k].toLocaleString("vi-VN")} ${label}`);
  if (!parts.length) return null;
  const day = typeof s.day === "string" && /^\d{4}-\d{2}-\d{2}$/.test(s.day) ? ` (${s.day.slice(8, 10)}/${s.day.slice(5, 7)})` : "";
  return parts.join(" · ") + day;
}
