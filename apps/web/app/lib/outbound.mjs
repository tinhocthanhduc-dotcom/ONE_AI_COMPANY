// ONE-042 (ADR-0005): e-mail from agent drafts. Same limits as outbound_email.py; the API checks
// everything again and only an owner can approve a send.
import { isUuid } from "./api.mjs";

export const MAX_TO = 254;
export const MAX_SUBJECT = 150;
export const MAX_BODY = 5000;
const EMAIL = /^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$/;
// Control characters: none in one-line fields; the body may keep tabs and line breaks.
const LINE_CONTROLS = /[\u0000-\u001f\u007f-\u009f\u2028\u2029]/;
const BODY_CONTROLS = /[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u2028\u2029]/;
const DRAFT_FIELDS = { sales: ["subject", "message"], marketing: ["title", "body"], customer_care: ["subject", "reply"] };

export const OUTBOUND_STATUS = {
  pending: "chờ gửi (kênh email tắt thì nằm chờ)", sending: "đang gửi", sent: "đã gửi",
  failed: "không gửi được", needs_reconciliation: "chưa rõ đã đến chưa: chủ kiểm hộp thư Đã gửi rồi xác nhận",
};
export const OUTBOUND_ERRORS = {
  rejected: "bị từ chối", invalid_payload: "nội dung không hợp lệ", egress_refused: "máy chủ SMTP không hợp lệ",
  tls_unavailable: "máy chủ không hỗ trợ TLS", tls_failed: "lỗi TLS", auth_failed: "sai tài khoản/mật khẩu ứng dụng SMTP",
  sender_refused: "địa chỉ gửi bị từ chối", recipient_refused: "người nhận bị từ chối", connect_failed: "không kết nối được máy chủ SMTP",
  data_refused: "máy chủ từ chối thư", delivery_unknown: "mất kết nối khi đang gửi", approval_invalid: "duyệt đã hết hạn hoặc policy đổi",
  owner_marked_failed: "chủ xác nhận không gửi được", lease_expired: "worker dừng giữa chừng",
  // ONE-046 WordPress
  not_connected: "chưa kết nối WordPress", secret_unavailable: "không mở được mật khẩu ứng dụng (kiểm khóa kênh)",
  role_too_broad: "user WordPress có quyền quản trị (Administrator hoặc quyền quản lý user/plugin): hãy dùng user Author/Editor riêng", redirect_refused: "địa chỉ site chuyển hướng: nhập đúng địa chỉ https cuối cùng",
  rest_unavailable: "site không mở REST API /wp-json", not_found: "không còn bài này trên site", schedule_passed: "đã quá giờ hẹn đăng, không đăng muộn",
  connection_changed: "kết nối kênh đã đổi sau khi duyệt: tạo lại yêu cầu đăng",
  // ONE-049 Facebook Page
  token_not_page: "token không phải token của Page (đang dùng token cá nhân): lấy lại Page access token",
  permission_missing: "token thiếu quyền pages_manage_posts / pages_read_engagement",
  rate_limited: "Facebook đang giới hạn tần suất: thử lại sau",
  // ONE-053 Brevo
  quota_exceeded: "tài khoản Brevo hết lượt gửi (cần mua thêm)", provider_unavailable: "Brevo lỗi liên tiếp, đã dừng lô",
  time_budget: "hết thời gian một lượt gửi, phần còn lại bỏ qua",
};

// ONE-046 (ADR-0006): WordPress posts from Marketing drafts. Same limits as outbound_wordpress.py.
export const MAX_WP_TITLE = 200;
export const MAX_WP_BODY = 20000;
const LOCAL_TIME = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/;

// "YYYY-MM-DDTHH:MM" typed as Vietnam time (datetime-local) → ISO with +07:00, or null.
export function vnLocalToIso(value) {
  const m = typeof value === "string" ? LOCAL_TIME.exec(value) : null;
  if (!m) return null;
  const [, y, mo, d, h, mi] = m.map(Number);
  const utc = new Date(Date.UTC(y, mo - 1, d, h - 7, mi));
  if (Number.isNaN(utc.getTime()) || utc.getUTCMinutes() !== mi) return null;
  const back = new Date(utc.getTime() + 7 * 3600 * 1000);
  if (back.getUTCFullYear() !== y || back.getUTCMonth() !== mo - 1 || back.getUTCDate() !== d || back.getUTCHours() !== h) return null;
  return `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:00+07:00`;
}

// Form → API body for POST /org/outbound/wordpress/prepare, or null. Empty time = post on approval.
export function wordpressBody(form) {
  const reportId = form.get("report_id");
  const index = form.get("draft_index");
  const title = text(form, "title", MAX_WP_TITLE)?.trim();
  const body = text(form, "body", MAX_WP_BODY);
  const when = form.get("publish_at");
  if (!isUuid(reportId) || typeof index !== "string" || !/^\d{1,2}$/.test(index)) return null;
  if (!title || LINE_CONTROLS.test(title)) return null;
  const clean = body === null ? null : body.replace(/\r\n?/g, "\n");
  if (clean === null || !clean.trim() || BODY_CONTROLS.test(clean)) return null;
  let publishAt = null;
  if (typeof when === "string" && when !== "") {
    publishAt = vnLocalToIso(when);
    if (!publishAt) return null;
  }
  const extra = planExtra(form);
  if (!extra) return null;
  return { report_id: reportId, draft_index: Number(index), title, body: clean, publish_at: publishAt, ...extra };
}

// ONE-050: optional content calendar item (its campaign code goes with the post) and, for Facebook,
// a link to the organization's own website (the API checks the site and adds UTM fields).
export const MAX_LINK = 500;
function planExtra(form, withLink = false) {
  const extra = {};
  const item = form.get("plan_item_id");
  if (typeof item === "string" && item !== "") {
    if (!isUuid(item)) return null;
    extra.plan_item_id = item;
  }
  const link = withLink ? form.get("link") : null;
  if (typeof link === "string" && link.trim() !== "") {
    const value = link.trim();
    if (value.length > MAX_LINK || !/^https:\/\/[^\s]+$/.test(value)) return null;
    extra.link = value;
  }
  return extra;
}

// Marketing drafts that can become a WordPress post: [{ index, title, body }].
export function postableDrafts(row) {
  const drafts = row?.kind === "marketing" && row?.report && Array.isArray(row.report.drafts) ? row.report.drafts : [];
  if (!isUuid(row?.id)) return [];
  return drafts.slice(0, 100).map((d, index) => ({
    index,
    title: typeof d?.title === "string" ? d.title.slice(0, MAX_WP_TITLE) : "",
    body: typeof d?.body === "string" ? d.body.slice(0, MAX_WP_BODY) : "",
  })).filter((d) => d.title.trim() && d.body.trim());
}

// Site address as the owner types it; the API checks it again (public https host, port 443).
export function wordpressConnectionBody(form) {
  const site = text(form, "site_url", 200)?.trim();
  const username = text(form, "username", 60)?.trim();
  const password = text(form, "app_password", 200)?.trim();
  if (!site || !/^https:\/\/[A-Za-z0-9.-]+(\/[A-Za-z0-9._~\/-]*)?$/.test(site)) return null;
  if (!username || LINE_CONTROLS.test(username) || username.includes(":")) return null;
  if (!password || password.length < 16 || LINE_CONTROLS.test(password)) return null;
  return { site_url: site, username, app_password: password };
}

// ONE-049 (ADR-0006): Facebook Page posts. Same limits as outbound_facebook.py.
export const MAX_FB_MESSAGE = 5000;

// Form → API body for POST /org/outbound/facebook/prepare, or null. Empty time = post on approval.
export function facebookBody(form) {
  const reportId = form.get("report_id");
  const index = form.get("draft_index");
  const raw = text(form, "message", MAX_FB_MESSAGE);
  const when = form.get("publish_at");
  if (!isUuid(reportId) || typeof index !== "string" || !/^\d{1,2}$/.test(index)) return null;
  const message = raw === null ? null : raw.replace(/\r\n?/g, "\n").trim();
  if (!message || BODY_CONTROLS.test(message)) return null;
  let publishAt = null;
  if (typeof when === "string" && when !== "") {
    publishAt = vnLocalToIso(when);
    if (!publishAt) return null;
  }
  const extra = planExtra(form, true);
  if (!extra) return null;
  return { report_id: reportId, draft_index: Number(index), message, publish_at: publishAt, ...extra };
}

// Marketing drafts as one Facebook text each: title, blank line, body (cut to the limit).
export function facebookDrafts(row) {
  return postableDrafts(row).map((d) => ({ index: d.index, title: d.title, message: `${d.title}\n\n${d.body}`.slice(0, MAX_FB_MESSAGE) }));
}

export function facebookConnectionBody(form) {
  const pageId = text(form, "page_id", 25)?.trim();
  const name = text(form, "page_name", 100)?.trim() || "";
  const token = text(form, "access_token", 500)?.trim();
  if (!pageId || !/^\d{5,25}$/.test(pageId)) return null;
  if (LINE_CONTROLS.test(name) || /[<>]/.test(name)) return null;
  if (!token || !/^[A-Za-z0-9_-]{40,500}$/.test(token)) return null;
  return { page_id: pageId, page_name: name, access_token: token };
}

// ONE-066: Messenger replies (owner-approved, inside the 24-hour window). Same limit as outbound_messenger.py.
export const MAX_MESSENGER = 2000;

// Customer Care chat drafts that can become a Messenger reply.
export function messengerDrafts(row) {
  const drafts = row?.kind === "customer_care" && row?.report && Array.isArray(row.report.chat_drafts) ? row.report.chat_drafts : [];
  if (!isUuid(row?.id)) return [];
  return drafts.slice(0, 100).map((d, index) => ({
    index, ref: typeof d?.ref === "string" ? d.ref.slice(0, 5) : `m${index + 1}`,
    message: typeof d?.reply === "string" ? d.reply.slice(0, MAX_MESSENGER) : "",
    closes: typeof d?.window_closes_at === "string" ? d.window_closes_at : "",
    ok: isUuid(d?.conversation_id),
  })).filter((d) => d.ok && d.message.trim());
}

// Form → API body for POST /org/outbound/messenger/prepare, or null.
export function messengerBody(form) {
  const reportId = form.get("report_id");
  const index = form.get("draft_index");
  const raw = text(form, "message", MAX_MESSENGER);
  if (!isUuid(reportId) || typeof index !== "string" || !/^\d{1,2}$/.test(index)) return null;
  const message = raw === null ? null : raw.replace(/\r\n?/g, "\n").trim();
  if (!message || BODY_CONTROLS.test(message)) return null;
  return { report_id: reportId, draft_index: Number(index), message };
}

// ONE-053 (ADR-0006 D6): bulk marketing e-mail through Brevo. Same limits as outbound_brevo.py; the API
// adds the "[QC]" label, the sender block and the opt-out line, and picks every consenting person (≤200).
export const MAX_BULK_SUBJECT = 145;
export const MAX_BULK_BODY = 5000;

export function bulkBody(form) {
  const reportId = form.get("report_id");
  const index = form.get("draft_index");
  const subject = text(form, "subject", MAX_BULK_SUBJECT)?.trim();
  const raw = text(form, "body", MAX_BULK_BODY);
  if (!isUuid(reportId) || typeof index !== "string" || !/^\d{1,2}$/.test(index)) return null;
  if (!subject || LINE_CONTROLS.test(subject)) return null;
  const body = raw === null ? null : raw.replace(/\r\n?/g, "\n").trim();
  if (!body || BODY_CONTROLS.test(body)) return null;
  return { report_id: reportId, draft_index: Number(index), subject, body };
}

// Sender identity required in every advertising e-mail (Decree 91/2020 Art. 19) + the Brevo API key.
export function brevoConnectionBody(form) {
  const value = (name, max) => text(form, name, max)?.trim() ?? null;
  const body = { sender_email: value("sender_email", 254), sender_name: value("sender_name", 100), phone: value("phone", 20),
    address: value("address", 200), website: value("website", 200) ?? "", api_key: value("api_key", 210) };
  if (!validEmail(body.sender_email) || !body.sender_name || /[<>"]/.test(body.sender_name)) return null;
  if (!body.phone || !/^\+?[0-9 .-]{8,20}$/.test(body.phone) || !body.address || /[<>]/.test(body.address)) return null;
  if (body.website && !/^https?:\/\/[^\s<>]+$/.test(body.website)) return null;
  if (!body.api_key || !/^xkeysib-[A-Za-z0-9-]{20,200}$/.test(body.api_key)) return null;
  if ([body.sender_name, body.address, body.website].some((v) => LINE_CONTROLS.test(v))) return null;
  return body;
}

// ONE-118: the website's inquiry feed (https, no query, no credentials) and the key the site generated.
export function webFormBody(form) {
  const feed = text(form, "feed_url", 300)?.trim() ?? "";
  const key = text(form, "key", 200)?.trim() ?? "";
  let url;
  try {
    url = new URL(feed);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" || url.port || url.username || url.password || url.search || url.hash) return null;
  if (!/^[A-Za-z0-9_.~+/=-]{24,200}$/.test(key)) return null;
  return { feed_url: feed, key };
}

// ONE-118: the worker's last read of the feed, in words.
const WEB_FORM_ERRORS = {
  unauthorized: "web từ chối khóa (khóa sai hoặc đã đổi)", not_found: "không thấy địa chỉ cổng trên web",
  http_error: "web báo lỗi", connect_failed: "không kết nối được web", bad_response: "web trả dữ liệu sai mẫu",
  too_large: "dữ liệu quá lớn", secret_unavailable: "không mở được khóa đã lưu (lưu lại kết nối)",
  blocked_address: "địa chỉ cổng trỏ vào mạng nội bộ, ONE không gọi",
  hourly_cap: "đã mở đủ 30 khách hỏi trong giờ, phần còn lại vào lượt sau",
};
export function webFormStatus(row) {
  if (!row || !row.checked_at) return "chưa đọc lần nào";
  if (row.error_code) return `lỗi: ${WEB_FORM_ERRORS[row.error_code] || "không rõ"}`;
  return `đọc tốt · lần này ${Number(row.last_created) || 0} yêu cầu mới · tổng ${Number(row.total_created) || 0}`;
}

// "brevo:12/15" (provider_message_id of a batch) -> "đã gửi 12/15 người".
export function bulkSummary(value) {
  const m = /^brevo:(\d{1,3})\/(\d{1,3})$/.exec(value || "");
  return m ? `đã gửi ${m[1]}/${m[2]} người` : "";
}

function text(form, name, max) {
  const value = form.get(name);
  return typeof value === "string" && value.length <= max ? value : null;
}

export function validEmail(value) {
  return typeof value === "string" && value.length <= MAX_TO && EMAIL.test(value) && value.split("@")[0].length <= 64;
}

// Form → API body for POST /org/outbound/prepare, or null.
export function prepareBody(form) {
  const reportId = form.get("report_id");
  const index = form.get("draft_index");
  const to = text(form, "to", MAX_TO)?.trim();
  const subject = text(form, "subject", MAX_SUBJECT)?.trim() ?? "";
  const body = text(form, "body", MAX_BODY);
  if (!isUuid(reportId) || typeof index !== "string" || !/^\d{1,2}$/.test(index)) return null;
  if (!validEmail(to) || LINE_CONTROLS.test(subject)) return null;
  // Browsers send textarea line breaks as CRLF; keep LF only.
  const clean = body === null ? null : body.replace(/\r\n?/g, "\n");
  if (clean === null || !clean.trim() || BODY_CONTROLS.test(clean)) return null;
  return { report_id: reportId, draft_index: Number(index), to, subject, body: clean };
}

// Drafts of a Sales/CSKH or Marketing report that can become an e-mail: [{ index, label, subject, body }].
export function sendableDrafts(row) {
  const fields = DRAFT_FIELDS[row?.kind];
  const drafts = row?.report && Array.isArray(row.report.drafts) ? row.report.drafts : [];
  // ONE-057 PR2: lead replies have their own form (the API fills the lead's address).
  if (!fields || !isUuid(row?.id) || row?.report?.mode === "one_leads") return [];
  return drafts.slice(0, 100).map((d, index) => {
    const subject = typeof d?.[fields[0]] === "string" ? d[fields[0]].slice(0, MAX_SUBJECT) : "";
    const body = typeof d?.[fields[1]] === "string" ? d[fields[1]].slice(0, MAX_BODY) : "";
    const who = row.kind === "sales" && typeof d?.customer_name === "string" ? d.customer_name : subject;
    return { index, label: who || `Bản nháp ${index + 1}`, subject, body };
  }).filter((d) => d.body.trim());
}
