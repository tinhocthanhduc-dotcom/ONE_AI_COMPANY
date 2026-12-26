// ONE-073 (ADR-0007 C01): "Việc" forms, checked before anything reaches the API (the API is the authority).
import { approveBody as restockBody } from "./restock.mjs";
import { isUuid } from "./api.mjs";
import { field, uuid } from "./forms.mjs";
import { amount } from "./goals.mjs";
import { quoteBody } from "./quote.mjs";

export const VIEWS = { open: "Đang mở", overdue: "Quá hạn", exceptions: "Chờ chủ", closed: "Đã đóng", all: "Tất cả" };
// ONE-185: lists opened from the CEO Command Center (home page); shown as a chip only while selected.
export const STATE_VIEWS = { accept: "Chờ nghiệm thu", unassigned: "Chưa giao", doing: "Đang làm",
  waiting: "Hệ thống đang chờ", done_month: "Xong tháng này" };
const DEPARTMENT = /^[a-z][a-z_]{0,29}$/;

// "?department=sales" from the home page, or "" (the API checks the key).
export function department(raw) {
  return typeof raw === "string" && DEPARTMENT.test(raw) ? raw : "";
}
export const LEVELS = { A: "Tự làm", "A+": "Tự làm theo quy tắc", B: "Chủ duyệt", C: "Chủ làm", person: "Người làm" };
export const ESCALATION = { 0: "", 1: "Đã nhắc", 2: "Đã báo CEO", 3: "Chờ chủ xử lý" };
export const EVENT_KINDS = { created: "Tạo", step: "Chuyển bước", note: "Ghi chú", assign: "Giao", reminder: "Nhắc (quá hạn)",
  escalate: "Báo CEO (quá hạn lần 2)", exception: "Chờ chủ (quá hạn lần 3)", closed: "Hoàn thành", cancelled: "Hủy", check: "Kiểm dữ liệu" };
// ONE-211: one line about the agents' work on a Việc, or null. `task` is the task holding the latest result.
const WORK = { working: "đang làm", checking: "đã làm, đang chờ kiểm", passed: "đã xong, kiểm đạt", to_owner: "đã giao lại cho chủ",
  dropped: "đã dừng vì có người nhận Việc này" };
export function agentWork(w) {
  if (!w || typeof w !== "object" || !Object.hasOwn(WORK, w.status)) return null;
  return { status: w.status, line: `${WORK[w.status]}${w.round === 2 ? " (lần 2)" : ""}`, role: w.role, checker: w.checker,
    reason: w.status === "to_owner" && typeof w.reason === "string" ? w.reason : "", task: isUuid(w.task_id) ? w.task_id : null };
}
export const OUTCOMES = { completed: "Đã xong", not_needed: "Không cần nữa", failed: "Không làm được",
  // ONE-084: debt collection (P6)
  paid: "Đã thu đủ", partly_paid: "Thu một phần, chủ cho đóng", stop_credit: "Ngưng bán chịu khách này",
  write_off: "Xóa nợ", legal: "Nhờ pháp lý",
  // ONE-085: customers due to buy again (P1)
  ordered: "Khách đã đặt hàng", no_need: "Hết nhu cầu", bought_elsewhere: "Mua nơi khác", price: "Chê giá",
  not_reached: "Không liên lạc được",
  // ONE-087: recurring ink (P5)
  delivered: "Đã giao, có đơn",
  // ONE-089: ONE's own billing
  issued: "Đã phát hành hóa đơn", extended: "Gia hạn cho khách", paused: "Tạm ngưng dịch vụ",
  // ONE-090: leads of ONE
  won: "Đã chốt khách", lost: "Khách không mua",
  // ONE-114: work reported by a department app
  handled_in_app: "Đã xử lý trong app",
  // ONE-226: purchase proposals (P7)
  skipped: "Không nhập đợt này", received: "Hàng đã về đủ",
  // ONE-227: repair follow-up (P4)
  agreed: "Khách đồng ý sửa", refused: "Khách không sửa", resolved: "Phiếu đã chuyển bước", collected: "Máy đã giao hoặc đã hẹn giao",
  kept: "Khách hẹn lấy sau", informed: "Đã báo khách" };
const STEP = /^[a-z][a-z0-9_]{0,39}$/;
const MAX_NOTE = 1000;

function optional(f, name, max) {
  const raw = f.get(name);
  if (raw === null || raw === "") return "";
  return field(f, name, max);
}

function vnTime(raw) {
  return typeof raw === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(raw) ? `${raw}:00+07:00` : null;
}

// "user:<uuid>" | "agent:<uuid>" | "" -> assignee object, null (none) or undefined (invalid)
export function assignee(raw) {
  if (raw === null || raw === "") return null;
  if (typeof raw !== "string") return undefined;
  const [type, id] = raw.split(":");
  return (type === "user" || type === "agent") && isUuid(id) && raw === `${type}:${id}` ? { type, id } : undefined;
}

// ONE-084: a customer's promise to pay: day (YYYY-MM-DD), optional amount and note; null when invalid.
export function promiseBody(f) {
  const day = f.get("promised_on");
  if (typeof day !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return null;
  const note = optional(f, "note", 500);
  if (note === null) return null;
  const body = { promised_on: day, note };
  const raw = f.get("amount_minor");
  if (typeof raw === "string" && raw.trim() !== "") {
    const value = amount(raw);
    if (value === null) return null;
    body.amount_minor = value;
  }
  return body;
}

// op -> (form) => [path, body, okCode] or null when the input is invalid.
export const OPS = {
  // ONE-207 (ADR-0009 chỗ 7): the owner approves the app item behind the Việc; the app does it on its next sync.
  app_approve: (f) => {
    const id = uuid(f, "case_id");
    return id ? [`/org/cases/${id}/app-decision`, { action: "approve" }, "app_decided"] : null;
  },
  // ONE-086: the owner (admin+) enters or corrects a quote on a quote case at its quote step.
  quote: (f) => {
    const id = uuid(f, "case_id");
    const body = quoteBody(f);
    return id && body ? [`/org/cases/${id}/quote`, body, "case_quoted"] : null;
  },
  // ONE-226: the owner's quantities for a purchase proposal.
  restock: (f) => {
    const id = uuid(f, "case_id");
    const body = restockBody(f);
    return id && body ? [`/org/cases/${id}/restock`, body, "case_restocked"] : null;
  },
  create: (f) => {
    const title = field(f, "title", 200);
    const department = f.get("department");
    const note = optional(f, "note", MAX_NOTE);
    const auto = f.get("assignee") === "auto"; // ONE-081: staff of the department with the lightest load
    const who = auto ? null : assignee(f.get("assignee"));
    if (!title || typeof department !== "string" || !/^[a-z][a-z_]{0,29}$/.test(department) || note === null || who === undefined) return null;
    const body = { process: "manual", title, department, note };
    if (who) body.assignee = who;
    if (auto) body.auto_assign = true;
    const due = f.get("due_at");
    if (due) {
      const iso = vnTime(due);
      if (!iso) return null;
      body.due_at = iso;
    }
    return ["/org/cases", body, "case_created"];
  },
  advance: (f) => {
    const id = uuid(f, "case_id");
    const step = f.get("to_step");
    const note = optional(f, "note", MAX_NOTE);
    if (!id || typeof step !== "string" || !STEP.test(step) || note === null) return null;
    const body = { to_step: step, note };
    const outcome = f.get("outcome");
    if (outcome) {
      if (step !== "done" || !Object.hasOwn(OUTCOMES, outcome)) return null;
      body.outcome = outcome;
    }
    return [`/org/cases/${id}/advance`, body, "case_moved"];
  },
  promise: (f) => {
    const id = uuid(f, "case_id");
    const body = promiseBody(f);
    return id && body ? [`/org/cases/${id}/promise`, body, "case_promised"] : null;
  },
  // ONE-109: a win-back or upsell case moves to a quote case (opened for the same customer).
  to_quote: (f) => {
    const id = uuid(f, "case_id");
    const note = optional(f, "note", 500);
    return id && note !== null ? [`/org/cases/${id}/to-quote`, { note }, "case_to_quote"] : null;
  },
  note: (f) => {
    const id = uuid(f, "case_id");
    const note = field(f, "note", MAX_NOTE);
    return id && note ? [`/org/cases/${id}/note`, { note }, "case_noted"] : null;
  },
  assign: (f) => {
    const id = uuid(f, "case_id");
    const who = assignee(f.get("assignee"));
    return id && who !== undefined ? [`/org/cases/${id}/assign`, { assignee: who }, "case_assigned"] : null;
  },
  cancel: (f) => {
    const id = uuid(f, "case_id");
    const note = optional(f, "note", MAX_NOTE);
    return id && note !== null ? [`/org/cases/${id}/cancel`, { note }, "case_cancelled"] : null;
  },
};

export function backTo(f) {
  const id = uuid(f, "case_id");
  return id ? `/cases/${id}` : "/cases";
}

export function view(raw) {
  return typeof raw === "string" && (Object.hasOwn(VIEWS, raw) || Object.hasOwn(STATE_VIEWS, raw)) ? raw : "open";
}


// ONE-207: what the Việc page shows for an app item: the approve button (owner, app allows it, nothing open) and the
// state of the last decision.
const DECISION = { pending: "Đã duyệt trên ONE, chờ app làm ở lượt đồng bộ kế tiếp (tối đa khoảng 10 phút).",
  taken: "App đang làm theo duyệt trên ONE.", done: "App đã làm theo duyệt trên ONE.", failed: "App không làm được theo duyệt trên ONE" };
export function appTask(body, role) {
  const t = body && typeof body.app_task === "object" && body.app_task ? body.app_task : null;
  if (!t) return { canApprove: false, note: "" };
  const d = t.decision && typeof t.decision === "object" ? t.decision : null;
  const open = d && (d.status === "pending" || d.status === "taken");
  const canApprove = role === "owner" && Array.isArray(t.actions) && t.actions.includes("approve") && !open;
  const expired = d && d.status === "failed" && d.error === "expired";
  const note = expired ? "Duyệt trên ONE đã hết hạn: quá 24 giờ app chưa làm. Bấm duyệt lại nếu vẫn muốn."
    : d && Object.hasOwn(DECISION, d.status) ? DECISION[d.status] + (d.status === "failed" ? " (xem dòng thời gian bên dưới)." : "") : "";
  return { canApprove, note };
}
