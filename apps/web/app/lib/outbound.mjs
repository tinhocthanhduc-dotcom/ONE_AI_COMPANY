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
const DRAFT_FIELDS = { sales: ["subject", "message"], marketing: ["title", "body"] };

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
};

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
  if (!fields || !isUuid(row?.id)) return [];
  return drafts.slice(0, 100).map((d, index) => {
    const subject = typeof d?.[fields[0]] === "string" ? d[fields[0]].slice(0, MAX_SUBJECT) : "";
    const body = typeof d?.[fields[1]] === "string" ? d[fields[1]].slice(0, MAX_BODY) : "";
    const who = row.kind === "sales" && typeof d?.customer_name === "string" ? d.customer_name : subject;
    return { index, label: who || `Bản nháp ${index + 1}`, subject, body };
  }).filter((d) => d.body.trim());
}
