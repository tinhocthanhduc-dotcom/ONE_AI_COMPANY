// ONE-081 (ADR-0007 D7, C03): "Việc của tôi" and staff profiles. Checked here before anything reaches the API
// (the API is the authority: a person can act only on their own cases).
import { field, uuid } from "./forms.mjs";
import { OUTCOMES, promiseBody } from "./cases.mjs";
import { amount } from "./goals.mjs";
import { openQuoteBody, quoteBody } from "./quote.mjs";

const MAX_NOTE = 1000;
export const ACTIONS = { accept: "Nhận việc", start: "Đang làm", done: "Xong", decline: "Không làm được" };

function optional(f, name, max) {
  const raw = f.get(name);
  if (raw === null || raw === "") return "";
  return field(f, name, max);
}

// op -> (form) => [path, body, okCode] or null when the input is invalid.
export function myAction(f) {
  const action = f.get("action");
  // ONE-086: open a quote case for oneself (no case id yet), and enter the quote on it.
  if (action === "open_quote") {
    const body = openQuoteBody(f);
    return body ? ["/org/my/cases", body, "my_quote_opened"] : null;
  }
  const id = uuid(f, "case_id");
  if (action === "quote") {
    const body = quoteBody(f);
    return id && body ? [`/org/my/cases/${id}/quote`, body, "my_quote"] : null;
  }
  // ONE-109: the customer is interested -> a quote case (the person enters the quote there).
  if (action === "to_quote") {
    const note = optional(f, "note", 500);
    return id && note !== null ? [`/org/my/cases/${id}/to-quote`, { note }, "my_to_quote"] : null;
  }
  // ONE-084: the customer promised to pay (debt collection, step "Gọi khách").
  if (action === "promise") {
    const body = promiseBody(f);
    return id && body ? [`/org/my/cases/${id}/promise`, body, "my_promise"] : null;
  }
  if (!id || typeof action !== "string" || !Object.hasOwn(ACTIONS, action)) return null;
  const outcome = f.get("outcome");
  const closing = action === "done" && typeof outcome === "string" && outcome !== "";
  if (closing && !Object.hasOwn(OUTCOMES, outcome)) return null;
  // A reason is required to decline, and to close with an outcome (ONE-085: "khách không mua").
  const note = action === "decline" || closing ? field(f, "note", MAX_NOTE) : optional(f, "note", MAX_NOTE);
  if (note === null) return null;
  const body = { note };
  if (closing) body.outcome = outcome;
  const raw = f.get("amount_minor");
  if (action === "done" && typeof raw === "string" && raw.trim() !== "") {
    const value = amount(raw);
    if (value === null) return null;
    body.amount_minor = value;
  }
  return [`/org/my/cases/${id}/${action}`, body, `my_${action}`];
}

// "Giao hàng, Sửa máy in" -> ["Giao hàng", "Sửa máy in"]; null when more than 10 or one is over 40 characters.
export function skills(raw) {
  if (typeof raw !== "string") return [];
  const list = raw.split(",").map((s) => s.trim()).filter(Boolean);
  return list.length <= 10 && list.every((s) => s.length <= 40) ? list : null;
}

export function profile(f) {
  const id = uuid(f, "user_id");
  const department = f.get("department");
  const list = skills(f.get("skills"));
  const capacity = Number(f.get("capacity"));
  if (!id || typeof department !== "string" || !/^[a-z][a-z_]{0,29}$/.test(department) || list === null
    || !Number.isInteger(capacity) || capacity < 1 || capacity > 100) return null;
  const body = { department, skills: list, capacity };
  // ONE-120: the person's code in the sales software (absent from the form: left unchanged; empty: cleared).
  const seller = f.get("seller_code");
  if (typeof seller === "string") {
    const code = seller.trim().split(/\s+/).filter(Boolean).join(" ");
    if (code.length > 100) return null;
    body.seller_code = code || null;
  }
  return [`/org/staff/${id}`, body, "staff_saved"];
}

// ---- ONE-120: targets of each person (owner only; the API is the authority) --------------------------------------
export const PERSON_KPIS = ["sales.revenue", "sales.orders", "sales.returning_revenue", "staff.collected"];
export const TARGET_SOURCE = { formula: "CEO chia", owner: "Chủ đặt" };
export const NOT_MEASURED = {
  future: "Tháng chưa tới",
  no_seller_code: "Chưa có mã người bán",
  no_seller_data: "Đơn chưa có cột người bán",
};

// action "target" (a figure) or "target_reset" (back to the CEO split) -> [path, body, okCode] or null.
export function personTarget(f) {
  const id = uuid(f, "user_id");
  const key = f.get("key");
  const m = typeof f.get("month") === "string" && /^\d{4}-(0[1-9]|1[0-2])$/.test(f.get("month")) ? f.get("month") : null;
  if (!id || !m || !PERSON_KPIS.includes(key)) return null;
  const path = `/org/staff/targets/${m}`;
  if (f.get("action") === "target_reset") return [path, { user_id: id, key, target: null }, "staff_target_reset"];
  const target = amount(f.get("target"));
  return target === null ? null : [path, { user_id: id, key, target }, "staff_target_set"];
}

// ---- ONE-106: accounts (owner only; the API is the authority and refuses everyone else) ----------------------------
export const ACCOUNT_ROLES = { operator: "Nhân viên", admin: "Quản lý" };
export const MIN_PASSWORD = 12; // must match onboard.MIN_PASSWORD in the API
const MAX_PASSWORD = 1024;
const EMAIL = /^[^@\s]{1,64}@[a-z0-9-]+(?:\.[a-z0-9-]+)+$/;

// Two entries that match, 12 to 1024 characters; null otherwise. Never trimmed: spaces are part of a password.
function newPassword(f) {
  const a = f.get("password");
  const b = f.get("password2");
  if (typeof a !== "string" || a !== b || a.length < MIN_PASSWORD || a.length > MAX_PASSWORD) return null;
  return a;
}

// -> [path, body, okCode], or [null, errorCode] when the input is refused here.
export function accountAction(f) {
  const action = f.get("action");
  if (action === "add") {
    const email = typeof f.get("email") === "string" ? f.get("email").trim().toLowerCase() : "";
    const name = field(f, "name", 200);
    const role = f.get("role");
    const department = f.get("department");
    if (email.length > 254 || !EMAIL.test(email) || !name || !Object.hasOwn(ACCOUNT_ROLES, role)
      || (department !== "" && (typeof department !== "string" || !/^[a-z][a-z_]{0,29}$/.test(department) || department === "owner"))) {
      return [null, "input"];
    }
    const password = newPassword(f);
    if (password === null) return [null, "staff_password"];
    return ["/org/staff/accounts", { email, name, role, department: department || null, password }, "staff_added"];
  }
  if (action === "assign_open") return ["/org/staff/assign-open", {}, "staff_assigned"];
  const id = uuid(f, "user_id");
  if (!id) return [null, "input"];
  if (action === "lock" || action === "unlock") {
    return [`/org/staff/${id}/status`, { status: action === "lock" ? "suspended" : "active" }, `staff_${action}ed`];
  }
  if (action === "password") {
    const password = newPassword(f);
    return password === null ? [null, "staff_password"] : [`/org/staff/${id}/password`, { password }, "staff_password_set"];
  }
  return [null, "input"];
}
