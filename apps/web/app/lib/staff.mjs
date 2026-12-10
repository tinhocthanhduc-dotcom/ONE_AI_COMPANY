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
  return [`/org/staff/${id}`, { department, skills: list, capacity }, "staff_saved"];
}
