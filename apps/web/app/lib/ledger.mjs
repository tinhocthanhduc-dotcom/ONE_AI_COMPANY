// ONE-038: form input of ONE's own ledger, checked before anything reaches the API (the API is the
// authority and answers only in the ONE organization). Records only: nothing sends or pays.
import { field, isoDate, oneOf, uuid } from "./forms.mjs";

const MAX_AMOUNT = 1_000_000_000_000;
const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;

function amount(form, name, allowZero = false) {
  const raw = form.get(name);
  if (typeof raw !== "string" || !/^\d{1,13}$/.test(raw.trim())) return null;
  const n = Number(raw.trim());
  return (allowZero ? n >= 0 : n >= 1) && n <= MAX_AMOUNT ? n : null;
}

function month(form, name) {
  const raw = form.get(name);
  return typeof raw === "string" && MONTH.test(raw) ? raw : null;
}

function day(form, name) {
  return isoDate(form.get(name));
}

function optional(form, name, max) {
  const raw = form.get(name);
  if (raw === null || raw === "") return "";
  return typeof raw === "string" && raw.trim().length <= max ? raw.trim() : null;
}

// op -> (form) => [path, body] or null when the input is invalid.
export const OPS = {
  plan: (f) => {
    const code = f.get("code");
    const name = field(f, "name", 200);
    const price = amount(f, "monthly_price_minor", true);
    if (typeof code !== "string" || !/^[A-Z0-9][A-Z0-9_-]{0,49}$/.test(code) || !name || price === null) return null;
    return ["/org/ledger/plans", { code, name, monthly_price_minor: price }];
  },
  customer: (f) => {
    const name = field(f, "name", 200);
    const note = optional(f, "note", 500);
    const raw = f.get("client_org_id");
    const client = raw === null || raw === "" ? null : uuid(f, "client_org_id");
    if (!name || note === null || (raw && !client)) return null;
    return ["/org/ledger/customers", { name, note, client_org_id: client }];
  },
  subscription: (f) => {
    const customer = uuid(f, "customer_id");
    const plan = uuid(f, "plan_id");
    const start = month(f, "start_month");
    if (!customer || !plan || !start) return null;
    return ["/org/ledger/subscriptions", { customer_id: customer, plan_id: plan, start_month: start }];
  },
  "subscription-end": (f) => {
    const id = uuid(f, "id");
    const end = month(f, "end_month");
    return id && end ? [`/org/ledger/subscriptions/${id}/end`, { end_month: end }] : null;
  },
  invoice: (f) => {
    const customer = uuid(f, "customer_id");
    const description = field(f, "description", 300);
    const value = amount(f, "amount_minor");
    const issue = day(f, "issue_date");
    const due = day(f, "due_date");
    if (!customer || !description || !value || !issue || !due || due < issue) return null;
    return ["/org/ledger/invoices", { customer_id: customer, description, amount_minor: value, issue_date: issue, due_date: due }];
  },
  "invoices-from-subscriptions": (f) => {
    const m = month(f, "month");
    const issue = day(f, "issue_date");
    return m && issue ? ["/org/ledger/invoices/from-subscriptions", { month: m, issue_date: issue }] : null;
  },
  "invoice-issue": (f) => {
    const id = uuid(f, "id");
    return id ? [`/org/ledger/invoices/${id}/issue`, {}] : null;
  },
  payment: (f) => {
    const invoice = uuid(f, "invoice_id");
    const value = amount(f, "amount_minor");
    const on = day(f, "received_on");
    const method = oneOf(f, "method", ["bank", "cash", "other"]);
    const reference = optional(f, "reference", 100);
    if (!invoice || !value || !on || !method || reference === null) return null;
    return ["/org/ledger/payments", { invoice_id: invoice, amount_minor: value, received_on: on, method, reference }];
  },
  expense: (f) => {
    const category = oneOf(f, "category", ["ai", "server", "other"]);
    const value = amount(f, "amount_minor");
    const on = day(f, "spent_on");
    const description = field(f, "description", 300);
    if (!category || !value || !on || !description) return null;
    return ["/org/ledger/expenses", { category, amount_minor: value, spent_on: on, description }];
  },
  "import-ai": (f) => {
    const m = month(f, "month");
    return m ? ["/org/ledger/expenses/import-ai", { month: m }] : null;
  },
  capital: (f) => {
    const kind = oneOf(f, "kind", ["contribution", "withdrawal"]);
    const value = amount(f, "amount_minor");
    const on = day(f, "occurred_on");
    const note = optional(f, "note", 300);
    if (!kind || !value || !on || note === null) return null;
    return ["/org/ledger/capital", { kind, amount_minor: value, occurred_on: on, note }];
  },
  // ONE-051: the owner says which invoice an unmatched bank transfer pays, or why it is not a payment.
  "bank-assign": (f) => {
    const id = uuid(f, "id");
    const invoice = uuid(f, "invoice_id");
    return id && invoice ? [`/org/ledger/bank-transactions/${id}/assign`, { invoice_id: invoice }] : null;
  },
  "bank-ignore": (f) => {
    const id = uuid(f, "id");
    const reason = field(f, "reason", 300);
    return id && reason ? [`/org/ledger/bank-transactions/${id}/ignore`, { reason }] : null;
  },
  void: (f) => {
    const kind = oneOf(f, "kind", ["invoices", "payments", "expenses", "capital"]);
    const id = uuid(f, "id");
    const reason = field(f, "reason", 300);
    return kind && id && reason ? [`/org/ledger/${kind}/${id}/void`, { reason }] : null;
  },
};

