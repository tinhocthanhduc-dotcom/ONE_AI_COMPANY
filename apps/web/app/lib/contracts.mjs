// ONE-096: contracts with customers. Checked here before anything reaches the API (the API is the authority).
import { isUuid } from "./api.mjs";
import { amount } from "./goals.mjs";
import { field, isoDate } from "./forms.mjs";

export const KINDS = {
  sale: { name: "Mua bán một lần", hint: "Bán hàng giao một hoặc vài đợt, thu cọc rồi thu nốt. Ví dụ: bán 10 máy in giao 2 đợt." },
  framework: { name: "Hợp đồng khung", hint: "Cung cấp trong một thời gian với giá trị cam kết. ONE tự cộng đơn của khách để so với cam kết." },
  service: { name: "Dịch vụ định kỳ", hint: "Bảo trì, cung cấp vật tư, kế toán… theo từng kỳ. ONE tự tạo lịch làm và thu từng kỳ." },
  rental: { name: "Cho thuê", hint: "Thuê máy, thuê thiết bị: thu tiền từng kỳ tới ngày hết hạn." },
  project: { name: "Dự án theo mốc", hint: "Lắp đặt, thi công, triển khai: nghiệm thu và thu tiền theo mốc." },
};
export const KIND_KEYS = Object.keys(KINDS);
export const ITEM_KINDS = { delivery: "Giao / thực hiện", payment: "Thu tiền", milestone: "Mốc nghiệm thu" };
export const STATUS = { active: "Đang chạy", done: "Đã xong", cancelled: "Đã hủy" };
export const ALERTS = { overdue: "Có hạng mục trễ hạn", expiring: "Sắp hết hạn (30 ngày)", behind: "Chậm so với cam kết" };
export const ITEM_ROWS = 4;
const PERIODIC = ["service", "rental"];

export function kindOf(raw) {
  return typeof raw === "string" && KIND_KEYS.includes(raw) ? raw : null;
}

export function statusOf(raw) {
  return typeof raw === "string" && (Object.hasOwn(STATUS, raw) || raw === "all") ? raw : "active";
}

function text(f, name, max) {
  const v = f.get(name);
  if (v === null || v === undefined) return "";
  return typeof v === "string" && v.trim().length <= max ? v.trim() : null;
}

function intIn(f, name, lo, hi) {
  const v = f.get(name);
  if (typeof v !== "string" || !/^\d{1,3}$/.test(v.trim())) return null;
  const n = Number(v.trim());
  return n >= lo && n <= hi ? n : null;
}

// Form -> POST /org/contracts body, or null when anything is invalid.
export function createBody(f) {
  const kind = kindOf(f.get("kind"));
  const title = field(f, "title", 200);
  const value = amount(f.get("value_minor"));
  const starts = isoDate(f.get("starts_on"));
  if (!kind || !title || value === null || !starts) return null;
  const code = text(f, "code", 50);
  const customerCode = text(f, "customer_code", 100);
  const customerName = text(f, "customer_name", 200);
  const note = text(f, "note", 1000);
  if ([code, customerCode, customerName, note].includes(null)) return null;
  const body = { kind, title, code, customer_code: customerCode, customer_name: customerName, value_minor: value, starts_on: starts, note };
  for (const name of ["signed_on", "ends_on"]) {
    const raw = f.get(name);
    if (raw === null || raw === "") continue;
    const day = isoDate(raw);
    if (!day) return null;
    body[name] = day;
  }
  if (body.ends_on && body.ends_on < starts) return null;
  if (PERIODIC.includes(kind)) {
    const every = intIn(f, "every_months", 1, 12);
    const count = intIn(f, "count", 1, 60);
    if (every === null || count === null) return null;
    body.schedule = { every_months: every, count };
    return body;
  }
  const items = [];
  for (let i = 0; i < ITEM_ROWS; i += 1) {
    const t = text(f, `item_title_${i}`, 200);
    if (t === null) return null;
    if (!t) continue;
    const k = f.get(`item_kind_${i}`);
    const due = isoDate(f.get(`item_due_${i}`));
    const raw = f.get(`item_amount_${i}`);
    const amt = raw === null || raw === "" ? 0 : amount(raw);
    if (!Object.hasOwn(ITEM_KINDS, k) || !due || amt === null) return null;
    items.push({ kind: k, title: t, due_on: due, amount_minor: amt });
  }
  body.items = items;
  return body;
}

// op -> (form) => [path, body, okCode] or null.
export const OPS = {
  create: (f) => {
    const body = createBody(f);
    return body ? ["/org/contracts", body, "contract_created"] : null;
  },
  status: (f) => {
    const id = f.get("contract_id");
    const status = f.get("status");
    return isUuid(id) && Object.hasOwn(STATUS, status) ? [`/org/contracts/${id}`, { status }, "contract_saved"] : null;
  },
  done: (f) => {
    const id = f.get("contract_id");
    const item = f.get("item_id");
    const done = f.get("done");
    return isUuid(id) && isUuid(item) && (done === "1" || done === "0")
      ? [`/org/contracts/${id}/items/${item}/done`, { done: done === "1" }, done === "1" ? "contract_item_done" : "contract_item_undone"] : null;
  },
};

export function backTo(f) {
  const s = statusOf(f.get("filter"));
  return s === "active" ? "/contracts" : `/contracts?status=${s}`;
}

export function vnd(v) {
  return Number.isSafeInteger(v) ? `${v.toLocaleString("vi-VN")} đ` : "—";
}

export function day(v) {
  return typeof v === "string" && /^\d{4}-\d{2}-\d{2}$/.test(v) ? `${v.slice(8)}/${v.slice(5, 7)}/${v.slice(0, 4)}` : "—";
}
