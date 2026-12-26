// ONE-114: department apps connected to ONE (Thiết lập › App kết nối). Checked here before anything reaches the API
// (the API is the authority, owner only). The key is shown once, on a page that is never cached.
import { field, isoDate, uuid } from "./forms.mjs";

export const SCOPES = {
  "tasks.write": "Gửi việc chờ thành Việc trong ONE",
  "inquiries.read": "Đọc khách hỏi (không có tên, SĐT)",
  "results.write": "Gửi kết quả theo tháng (bài, khách hỏi, đơn, doanh thu)",
  "briefs.read": "Nhận việc ONE giao (chiến dịch)",
  "inquiries.write": "Gửi khách hỏi mới của kênh app nối (không SĐT)",
  "messages.send": "Gửi Zalo tin anh/chị đã duyệt (nhắc nợ, hỏi thăm)",
  "content.read": "Đọc kế hoạch video và nhận làm video",
  "reports.read": "Đọc bản tin sáng để gửi Zalo cho giám đốc",
  "reviews.write": "Gửi đánh giá Google (không tên người đánh giá)",
  "reviews.reply": "Đăng lên Google câu trả lời đánh giá anh/chị đã duyệt",
  "sends.log": "Đọc công tắc Tin gửi đi và báo tin đã gửi",
  "channels.public": "App giữ kênh web, Facebook, Messenger, email hàng loạt (ONE không tự đăng/gửi ở các kênh này)",
  "targets.read": "Đọc chỉ tiêu ONE chia cho từng nhân viên bán hàng (theo mã người bán)",
  "answers.read": "Hỏi ONE thay giám đốc qua Zalo (có tên khách và số nợ, không có lãi và giá vốn)",
};
// Not ticked when adding an app: sending to customers (ONE-153), reading the owner's brief (ONE-158), posting review
// replies on Google (ONE-160) and holding the public channels (ONE-203), answers that name
// customers (ONE-228) are given on purpose.
export const OFF_BY_DEFAULT = ["messages.send", "reports.read", "reviews.reply", "channels.public", "answers.read"];
const DEPARTMENT = /^[a-z][a-z_]{0,29}$/;
const BASE_URL = /^https?:\/\/[A-Za-z0-9.-]+(:[0-9]{1,5})?$/;

export function baseUrl(raw) {
  if (typeof raw !== "string") return null;
  const url = raw.trim().replace(/\/+$/, "");
  return url.length <= 200 && BASE_URL.test(url) ? url : null;
}

// op -> [path, body, okCode] or null when the input is invalid.
export function appAction(f) {
  const op = f.get("op");
  if (op === "create") {
    const name = field(f, "name", 80);
    const department = f.get("department");
    const url = baseUrl(f.get("base_url"));
    const scopes = f.getAll("scopes").filter((s) => typeof s === "string" && Object.hasOwn(SCOPES, s));
    if (!name || typeof department !== "string" || !DEPARTMENT.test(department) || !url || scopes.length === 0) return null;
    return ["/org/apps", { name, department, base_url: url, scopes: [...new Set(scopes)] }, "app_created"];
  }
  if (op === "scopes") {
    const id = uuid(f, "app_id");
    const scopes = f.getAll("scopes").filter((s) => typeof s === "string" && Object.hasOwn(SCOPES, s));
    return id && scopes.length ? [`/org/apps/${id}/scopes`, { scopes: [...new Set(scopes)] }, "app_scopes"] : null;
  }
  // ONE-153 (review #324 M1): the data source whose customer codes are the app's own; "" unties.
  if (op === "customer_source") {
    const id = uuid(f, "app_id");
    const raw = f.get("source_id");
    if (!id || typeof raw !== "string") return null;
    if (raw === "") return [`/org/apps/${id}/customer-source`, { source_id: null }, "app_source"];
    const source = uuid(f, "source_id");
    return source ? [`/org/apps/${id}/customer-source`, { source_id: source }, "app_source"] : null;
  }
  if (op === "revoke") {
    const id = uuid(f, "app_id");
    return id ? [`/org/apps/${id}/revoke`, {}, "app_revoked"] : null;
  }
  return null;
}

// The link of a Việc that came from an app: only an absolute http(s) address is shown.
export function appLink(value) {
  if (typeof value !== "string" || value.length > 520) return null;
  try {
    const u = new URL(value);
    return (u.protocol === "https:" || u.protocol === "http:") && !u.username && !u.password ? u.toString() : null;
  } catch {
    return null;
  }
}

// Plain text shown once after connecting an app. Never cached, never put in a URL.
export function keyText(name, key) {
  return [
    `App kết nối: ${name}`,
    "",
    "Khóa của app (chỉ hiện MỘT lần, ONE không lưu khóa này):",
    key,
    "",
    "Dán vào file cấu hình của app, ví dụ:",
    `ONE_FEED_KEY=${key}`,
    "",
    "Mất khóa thì vào ONE › Thiết lập › App kết nối, ngắt app này rồi kết nối lại.",
    "",
  ].join("\n");
}

// ONE-121: whole number 0..max from a form field ("" counts as 0); null when not a whole number in range.
function whole(f, name, max) {
  const raw = f.get(name);
  if (raw === null || raw === "") return 0;
  if (typeof raw !== "string" || !/^\d{1,13}$/.test(raw.trim())) return null;
  const n = Number(raw.trim());
  return n <= max ? n : null;
}

// ONE-121: work handed to an app. op -> [path, body, okCode] or null when the input is invalid.
export function briefAction(f) {
  const op = f.get("op");
  if (op === "create") {
    const appId = uuid(f, "app_id");
    const title = field(f, "title", 160);
    const products = typeof f.get("products") === "string" ? f.get("products").trim().slice(0, 500) : "";
    const note = typeof f.get("note") === "string" ? f.get("note").trim().slice(0, 1000) : "";
    const start = isoDate(f.get("start_on"));
    const due = isoDate(f.get("due_on"));
    const gi = whole(f, "goal_inquiries", 100000);
    const go = whole(f, "goal_orders", 100000);
    const budget = whole(f, "budget", 1000000000000);
    if (!appId || !title || !start || !due || start > due || gi === null || go === null || budget === null) return null;
    return ["/org/app-briefs", { app_id: appId, title, products, note, goal_inquiries: gi, goal_orders: go,
      budget_minor: budget, start_on: start, due_on: due }, "brief_created"];
  }
  if (op === "send" || op === "cancel") {
    const id = uuid(f, "brief_id");
    return id ? [`/org/app-briefs/${id}/${op}`, {}, op === "send" ? "brief_sent" : "brief_cancelled"] : null;
  }
  return null;
}

export const BRIEF_STATUS = { draft: "Nháp", sent: "Đã gửi, chờ app nhận", accepted: "App đã nhận", cancelled: "Đã hủy" };
// ONE-181: where the app's record stands (the app reports it) and ONE's verdict once the brief is over.
export const BRIEF_APP_STATE = { planning: "App đang lập kế hoạch", running: "Đang chạy", paused: "Tạm dừng", ended: "App báo đã kết thúc",
  reviewed: "App đã đánh giá" };
export const BRIEF_OUTCOME = { met: "Đạt", partly: "Đạt một phần", missed: "Không đạt", no_goal: "Không đặt mục tiêu", not_taken: "App chưa nhận" };

// ONE-184: today's work by the plan (content per channel, each app's briefs), counts only.
const WORK_CHANNEL_VI = { wordpress: "bài web", facebook_page: "bài Facebook", video: "video", zalo_oa: "bài Zalo OA", google_business: "bài Google" };
export function workLines(work) {
  if (!work || typeof work !== "object") return [];
  const out = [];
  const content = work.content && typeof work.content === "object" ? Object.entries(work.content).filter(([, n]) => Number.isInteger(n) && n > 0) : [];
  if (content.length) out.push("Nội dung: " + content.sort().map(([ch, n]) => `${n} ${WORK_CHANNEL_VI[ch] || String(ch)}`).join(", "));
  for (const a of Array.isArray(work.apps) ? work.apps.slice(0, 10) : []) {
    if (!a || typeof a !== "object") continue;
    const parts = [`${Number(a.running) || 0} chiến dịch đang chạy`];
    if (Number(a.starting)) parts.push(`${Number(a.starting)} bắt đầu`);
    if (Number(a.ending)) parts.push(`${Number(a.ending)} hết hạn hôm nay`);
    out.push(`${String(a.name || "App")}: ${parts.join(", ")}`);
  }
  return out;
}


// ONE-191: the morning brief's line on the day before (counts only), or null when nothing was planned, posted or late.
export function yesterdayLine(y) {
  if (!y || typeof y !== "object") return null;
  const n = (k) => (Number.isInteger(y[k]) && y[k] > 0 ? y[k] : 0);
  if (!n("planned") && !n("posted") && !n("late")) return null;
  let line = `Hôm qua: kế hoạch ${n("planned")} bài, đã đăng ${n("posted")}`;
  if (n("late")) line += `, ${n("late")} bài trễ chưa đăng (tính đến nay)`;
  if (n("views")) line += `, +${n("views").toLocaleString("vi-VN")} lượt xem`;
  return `${line}, ${n("inquiries")} khách hỏi`;
}

const CEO_VI = {
  asked: "CEO đang chia việc", planning: "CEO đang chia việc",
  no_ceo: "chưa có agent CEO hoạt động: anh tự chia ở trang Giao việc",
  budget: "agent CEO hết hạn mức chi phí: anh tự chia ở trang Giao việc", too_many: "đã hỏi CEO quá nhiều lần",
};
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

// ONE-192: the day plan lines of the morning brief ([{text, href}]); same words as the Zalo text.
export function dayPlanLines(s) {
  if (!s || typeof s !== "object") return [];
  const n = (o, k) => (Number.isInteger(o?.[k]) && o[k] > 0 ? o[k] : 0);
  const href = (o) => (typeof o?.request_id === "string" && UUID.test(o.request_id) ? `/requests/${o.request_id}` : null);
  const out = [];
  const t = s.today;
  if (t && typeof t === "object") {
    out.push({ text: n(t, "total") ? `Kế hoạch hôm nay: ${n(t, "total")} Việc CEO đã chia`
      : `Kế hoạch hôm nay: ${CEO_VI[t.ceo] || "chưa chia Việc"}`, href: href(t) });
  }
  const y = s.yesterday;
  if (y && typeof y === "object" && n(y, "total")) {
    let line = `Kế hoạch hôm qua: ${n(y, "done")}/${n(y, "total")} Việc xong`;
    if (n(y, "open")) line += `, ${n(y, "open")} còn mở`;
    if (n(y, "overdue")) line += ` (${n(y, "overdue")} quá hạn)`;
    out.push({ text: line, href: href(y) });
  }
  return out;
}

// ONE-206 (ADR-0009 chỗ 6): the apps' weekly analysis notes, shown as the app's own words (plain text, never HTML).
const WEEK = /^\d{4}-\d{2}-\d{2}$/;

export function appNotes(list) {
  if (!Array.isArray(list)) return [];
  return list.filter((n) => n && typeof n.app === "string" && typeof n.text === "string" && n.text.trim() && WEEK.test(n.period))
    .slice(0, 5).map((n) => ({ app: n.app, text: n.text, week: `${n.period.slice(8, 10)}/${n.period.slice(5, 7)}` }));
}
