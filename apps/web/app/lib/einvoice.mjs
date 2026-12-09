// ONE-058: e-invoice drafts of ONE's own invoices (level C), checked before anything reaches the API.
import { isUuid } from "./api.mjs";
import { field, uuid } from "./forms.mjs";

// Must match einvoice.VAT_RATES in the API (the API is the authority).
export const VAT_RATES = { "10": "10%", "8": "8%", "5": "5%", "0": "0%", KCT: "Không chịu thuế (KCT)", KKKNT: "Không kê khai, nộp thuế (KKKNT)" };
export const MAX_EXPORT = 100;
const TAX_CODE = /^[0-9]{10}(-[0-9]{3})?$/;
const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const REF = /^[A-Za-z0-9][A-Za-z0-9/._-]{0,59}$/;

function optional(f, name, max) {
  const raw = f.get(name);
  if (raw === null || raw === "") return "";
  return field(f, name, max);
}

// op -> (form) => [path, body, okCode] or null when the input is invalid.
export const OPS = {
  buyer: (f) => {
    const id = uuid(f, "customer_id");
    const legal = optional(f, "legal_name", 400);
    const tax = optional(f, "tax_code", 14);
    const address = optional(f, "address", 400);
    const email = optional(f, "invoice_email", 254);
    if (!id || legal === null || tax === null || address === null || email === null) return null;
    if ((tax && !TAX_CODE.test(tax)) || (email && !EMAIL.test(email))) return null;
    return [`/org/ledger/customers/${id}/invoice-info`, { legal_name: legal, tax_code: tax, address, invoice_email: email }, "einvoice_buyer"];
  },
  ref: (f) => {
    const id = uuid(f, "invoice_id");
    const ref = field(f, "ref", 60);
    const on = f.get("issued_on");
    if (!id || !ref || !REF.test(ref) || typeof on !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(on)) return null;
    return [`/org/ledger/invoices/${id}/einvoice-ref`, { ref, issued_on: on }, "einvoice_ref"];
  },
};

// The export body, or null. No default VAT rate and no default for "amount includes VAT": the owner chooses.
export function exportBody(f) {
  const ids = f.getAll("invoice_id");
  if (ids.length < 1 || ids.length > MAX_EXPORT) return null;
  const valid = [...new Set(ids)];
  if (!valid.every(isUuid)) return null;
  const rate = f.get("vat_rate");
  if (typeof rate !== "string" || !Object.hasOwn(VAT_RATES, rate)) return null;
  const mode = f.get("amount_includes_vat");
  if (mode !== "yes" && mode !== "no") return null;
  return { invoice_ids: valid, vat_rate: rate, amount_includes_vat: mode === "yes" };
}
