// ONE-052: consent register forms, checked before anything reaches the API (the API is the authority).
import { field, isoDate, oneOf, uuid } from "./forms.mjs";

export const SOURCES = { form: "Phiếu/biểu mẫu đăng ký", in_person: "Đồng ý trực tiếp tại cửa hàng", phone_call: "Đồng ý qua điện thoại", website: "Đăng ký trên website", import: "Danh sách đăng ký có sẵn", other: "Khác" };
export const MAX_IMPORT = 500;

function common(f) {
  const channel = oneOf(f, "channel", ["email", "phone"]);
  const source = oneOf(f, "source", Object.keys(SOURCES));
  const day = isoDate(f.get("consent_on"));
  const evidence = field(f, "evidence", 500);
  return channel && source && day && evidence ? { channel, source, consent_on: day, evidence } : null;
}

// "địa chỉ, tên" per line; blank lines skipped. null when a line is too long or there are none/too many.
export function importRows(raw) {
  if (typeof raw !== "string") return null;
  const rows = [];
  for (const line of raw.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const [address, ...rest] = trimmed.split(/[,;\t]/);
    const label = rest.join(" ").trim();
    if (!address.trim() || address.trim().length > 254 || label.length > 200) return null;
    rows.push({ address: address.trim(), label });
  }
  return rows.length >= 1 && rows.length <= MAX_IMPORT ? rows : null;
}

// op -> (form) => [path, body, okCode] or null when the input is invalid.
export const OPS = {
  add: (f) => {
    const base = common(f);
    const address = field(f, "address", 254);
    const raw = f.get("label");
    const label = raw === null || raw === "" ? "" : field(f, "label", 200);
    return base && address && label !== null ? ["/org/consents", { ...base, address, label }, "consent_added"] : null;
  },
  import: (f) => {
    const base = common(f);
    const rows = importRows(f.get("rows"));
    return base && rows ? ["/org/consents/import", { ...base, rows }, "consent_imported"] : null;
  },
  withdraw: (f) => {
    const id = uuid(f, "id");
    return id ? [`/org/consents/${id}/withdraw`, {}, "consent_withdrawn"] : null;
  },
  erase: (f) => {
    const id = uuid(f, "id");
    return id && f.get("confirm") === "XOA" ? [`/org/consents/${id}/erase`, {}, "consent_erased"] : null;
  },
};
