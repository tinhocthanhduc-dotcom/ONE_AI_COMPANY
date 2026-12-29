// ONE-238: how the content calendar is shown: tabs by what needs doing, channel chips, days, month grid.
// Pure helpers, tested in contentplan238.test.mjs. Filters live in the address (?xem=&kenh=&kieu=), no client JS.
import { isUuid } from "./api.mjs";
import { CHANNEL_LABELS, validMonth } from "./contentplan.mjs";

const DAY = /^\d{4}-\d{2}-\d{2}$/;
const OUT = new Set(["sent", "posted"]);
// States that wait for a person, whatever the day is.
const STUCK = { awaiting_approval: "warn", failed: "bad", needs_reconciliation: "bad", rejected: "warn", expired: "warn" };

export const TABS = [
  { key: "can-xu-ly", label: "Cần để ý", hint: "Quá ngày, lỗi, chờ duyệt" },
  { key: "sap-dang", label: "Sắp đăng", hint: "Từ hôm nay trở đi" },
  { key: "da-dang", label: "Đã đăng", hint: "" },
  { key: "bo-qua", label: "Bỏ qua", hint: "Khôi phục được" },
  { key: "tat-ca", label: "Tất cả", hint: "Cả tháng" },
];

// "YYYY-MM-DD" of a moment in Vietnam time.
export function vnToday(now = new Date()) {
  return new Date(now.getTime() + 7 * 3600 * 1000).toISOString().slice(0, 10);
}

export const isOut = (item) => OUT.has(item?.state);

// Skipped by the owner or the app and not posted. The API's `state` follows the approval once a post was prepared,
// so a skipped item can still read "rejected" or "awaiting_approval": `status` is what says it is skipped.
export const isSkipped = (item) => !isOut(item) && (item?.status === "skipped" || item?.state === "skipped");

// What a row offers: the edit form, and which status its button asks for (null: no button).
export function actionsOf(item) {
  if (isOut(item)) return { edit: false, status: null };
  return isSkipped(item) ? { edit: false, status: "planned" } : { edit: true, status: "skipped" };
}

// The hidden field that tells itemBody which texts the row carries; none for a website / Facebook post.
export function markerOf(channel) {
  return { video: "video", zalo_oa: "oa", google_business: "google" }[channel] ?? null;
}

// What the owner can do now about an item: { text, href? }, or null when nothing is needed.
export function nextStep(item, today) {
  const { state } = item;
  const approval = isUuid(item.approval_id) ? `/approvals#${item.approval_id}` : "/approvals";
  if (isOut(item)) return null;
  if (state === "failed" || state === "needs_reconciliation") return { text: "Xem lỗi ở Thư và bài chờ gửi", href: "/outbound" };
  if (isSkipped(item)) {
    // Skipping never withdraws a post that was already prepared.
    if (state === "awaiting_approval") return { text: "Bài đã soạn vẫn chờ duyệt: mở để từ chối", href: approval };
    if (state === "approved") return { text: "Bài đã duyệt vẫn có thể đăng: xem ở Thư và bài chờ gửi", href: "/outbound" };
    return null;
  }
  if (state === "awaiting_approval") return { text: "Xem và duyệt", href: approval };
  if (state === "rejected" || state === "expired") return { text: "Soạn lại từ báo cáo Marketing, hoặc bỏ qua." };
  if (state === "proposed") return { text: "Chờ anh duyệt kế hoạch, app chưa thấy mục này", href: "/action-plans" };
  if (!daysLate(item, today)) return null;
  if (state === "in_app") {
    return { text: item.channel === "video" ? "Tải video thành phẩm lên app Marketing, dời ngày hoặc bỏ qua."
      : "App Marketing chưa báo đã đăng: xem bài trong app, dời ngày hoặc bỏ qua." };
  }
  if (state === "approved") return { text: "Đã duyệt nhưng chưa thấy đăng: xem ở Thư và bài chờ gửi", href: "/outbound" };
  return { text: "Chưa ai soạn: dời ngày hoặc bỏ qua." };
}

function utc(day) {
  return typeof day === "string" && DAY.test(day) ? Date.parse(`${day}T00:00:00Z`) : NaN;
}

// Days past the planned day for an item that has not gone out; 0 when it is not late.
export function daysLate(item, today) {
  if (isOut(item) || isSkipped(item) || item?.state === "proposed") return 0; // ONE-239: nobody has to do it yet
  const late = Math.round((utc(today) - utc(item?.planned_on)) / 86400000);
  return late > 0 ? late : 0;
}

// The one tab (besides "Tất cả") an item sits in.
export function tabOf(item, today) {
  if (isSkipped(item)) return "bo-qua";
  if (isOut(item)) return "da-dang";
  return Object.hasOwn(STUCK, item?.state ?? "") || daysLate(item, today) ? "can-xu-ly" : "sap-dang";
}

export function toneOf(item, today) {
  if (isOut(item)) return "ok";
  if (isSkipped(item)) return "off";
  if (Object.hasOwn(STUCK, item?.state ?? "")) return STUCK[item.state];
  if (daysLate(item, today)) return "late";
  return item?.state === "in_app" || item?.state === "approved" ? "busy" : "";
}

// What to show for the filters asked. An unknown tab falls back to the first useful one, an unknown channel to all.
export function pickView(items, { xem, kenh, kieu } = {}, today) {
  const channels = Object.keys(CHANNEL_LABELS).filter((key) => items.some((i) => i.channel === key));
  const channel = channels.includes(kenh) ? kenh : "";
  const mine = channel ? items.filter((i) => i.channel === channel) : items;
  const counts = Object.fromEntries(TABS.map((t) => [t.key, 0]));
  for (const i of mine) {
    counts[tabOf(i, today)] += 1;
    counts["tat-ca"] += 1;
  }
  const tab = TABS.some((t) => t.key === xem) ? xem
    : ["can-xu-ly", "sap-dang", "da-dang"].find((key) => counts[key]) || "tat-ca";
  const inTab = (i) => tab === "tat-ca" || tabOf(i, today) === tab;
  const grid = kieu === "lich";
  // The month grid shows the whole month, so its channel numbers are not cut by a tab; skipped items stay out of it.
  const counted = (i) => (grid ? !isSkipped(i) : inTab(i));
  return {
    tab, channel, grid, counts,
    channels: channels.map((key) => ({ key, label: CHANNEL_LABELS[key], count: items.filter((i) => i.channel === key && counted(i)).length })),
    channelTotal: items.filter(counted).length,
    shown: mine.filter(counted),
  };
}

// The row just saved when it is no longer in the list shown (skipped, restored, moved to another day): where it went.
export function movedTo(items, view, muc, today) {
  const item = isUuid(muc) ? items.find((i) => i.id === muc) : null;
  if (!item || view.shown.includes(item)) return null;
  return { item, tab: TABS.find((t) => t.key === tabOf(item, today)) };
}

// Items by day, earliest first; posted items newest first (the last post is the one the owner checks).
export function byDay(items, tab) {
  const days = new Map();
  for (const i of items) {
    const key = String(i.planned_on);
    if (!days.has(key)) days.set(key, []);
    days.get(key).push(i);
  }
  const out = [...days].map(([day, list]) => ({ day, items: list })).sort((a, b) => (a.day < b.day ? -1 : 1));
  return tab === "da-dang" ? out.reverse() : out;
}

const WEEKDAYS = ["Chủ Nhật", "Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy"];
export const GRID_HEAD = [...WEEKDAYS.slice(1), WEEKDAYS[0]];

// "Thứ Sáu 18/12"; the text itself when it is not a day.
export function dayTitle(day) {
  const ms = utc(day);
  return Number.isNaN(ms) ? String(day ?? "") : `${WEEKDAYS[new Date(ms).getUTCDay()]} ${shortDay(day)}`;
}

export function shortDay(day) {
  return typeof day === "string" && DAY.test(day) ? `${day.slice(8)}/${day.slice(5, 7)}` : "";
}

// "2026-12" → "12/2026".
export function monthTitle(month) {
  return `${month.slice(5)}/${month.slice(0, 4)}`;
}

export function monthRange(month) {
  const last = new Date(Date.UTC(Number(month.slice(0, 4)), Number(month.slice(5)), 0)).getUTCDate();
  return { first: `${month}-01`, last: `${month}-${String(last).padStart(2, "0")}`, days: last };
}

// The month as Monday-first cells: null before the 1st and after the last day.
export function monthCells(month, items) {
  const { first, days } = monthRange(month);
  const lead = (new Date(utc(first)).getUTCDay() + 6) % 7;
  const cells = Array(lead).fill(null);
  for (let n = 1; n <= days; n += 1) {
    const day = `${month}-${String(n).padStart(2, "0")}`;
    cells.push({ day, items: items.filter((i) => i.planned_on === day) });
  }
  while (cells.length % 7) cells.push(null);
  return cells;
}

// The topic without the opening words every item of a kind shares, for the narrow month grid.
export function shortTopic(topic) {
  const s = typeof topic === "string" ? topic : "";
  return s.replace(/^(Giới thiệu sản phẩm|Video giới thiệu):\s*/, "") || s;
}

// Address of the page with these filters; only known values get in.
export function planHref({ month, xem = "", kenh = "", kieu = "", muc = "" }) {
  const q = new URLSearchParams();
  if (validMonth(month)) q.set("month", month);
  if (TABS.some((t) => t.key === xem)) q.set("xem", xem);
  if (Object.hasOwn(CHANNEL_LABELS, kenh)) q.set("kenh", kenh);
  if (kieu === "lich") q.set("kieu", kieu);
  if (isUuid(muc)) q.set("muc", muc);
  const s = q.toString();
  return s ? `/content-plan?${s}` : "/content-plan";
}

// Where a saved row goes back to: same month, same filters, and which row it was.
export function backFrom(form) {
  const get = (key) => (typeof form.get(key) === "string" ? form.get(key) : "");
  return planHref({ month: get("month"), xem: get("xem"), kenh: get("kenh"), muc: get("item_id") });
}
