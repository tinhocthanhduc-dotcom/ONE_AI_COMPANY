// ONE-186 (CC2): the owner's requests to departments. Forms are checked here before they reach the API (the API is
// the authority); view helpers turn API JSON into plain strings and numbers.
import { field, uuid } from "./forms.mjs";

export const MAX_ITEMS = 10;
export const FORM_ROWS = 5;
const DEPARTMENT = /^[a-z][a-z_]{0,29}$/;
const DAY = /^\d{4}-\d{2}-\d{2}$/;

export const STAGES = {
  review: "Chờ anh/chị nghiệm thu",
  running: "Đang làm",
  accepted: "Đã nghiệm thu",
  cancelled: "Đã hủy",
};

function optional(f, name, max) {
  const raw = f.get(name);
  if (raw === null || raw === "") return "";
  return field(f, name, max);
}

// Rows item_department_<n> / item_title_<n>, n = 0..FORM_ROWS-1. Empty titles are skipped; a title without a valid
// department (or the other way round with a title) makes the whole form invalid (null).
export function items(f, rows = FORM_ROWS) {
  const out = [];
  for (let i = 0; i < rows; i += 1) {
    const title = f.get(`item_title_${i}`);
    if (title === null || (typeof title === "string" && title.trim() === "")) continue;
    const t = field(f, `item_title_${i}`, 200);
    const d = f.get(`item_department_${i}`);
    if (!t || typeof d !== "string" || !DEPARTMENT.test(d)) return null;
    out.push({ department: d, title: t });
  }
  return out.length <= MAX_ITEMS ? out : null;
}

export const OPS = {
  create: (f) => {
    const title = field(f, "title", 200);
    const result = optional(f, "result", 2000);
    const due = f.get("due_on");
    const list = items(f);
    if (!title || result === null || typeof due !== "string" || !DAY.test(due) || !list || list.length === 0) return null;
    return ["/org/requests", { title, result, due_on: due, items: list }, "request_created"];
  },
  add: (f) => {
    const id = uuid(f, "request_id");
    const list = items(f);
    if (!id || !list || list.length === 0) return null;
    return [`/org/requests/${id}/items`, { items: list }, "request_items"];
  },
  decide: (f) => {
    const id = uuid(f, "request_id");
    const verdict = f.get("verdict");
    const note = optional(f, "note", 1000);
    if (!id || !["accept", "redo", "cancel"].includes(verdict) || note === null) return null;
    const body = { verdict, note };
    if (verdict === "redo") {
      const list = items(f);
      if (!list || list.length === 0 || !note) return null;
      body.items = list;
    }
    return [`/org/requests/${id}/decide`, body, `request_${verdict}`];
  },
};

export function backTo(f) {
  const id = uuid(f, "request_id");
  return id ? `/requests/${id}` : "/requests";
}

const int = (v) => (Number.isInteger(v) && v >= 0 ? v : 0);

// "Xong 2/3 việc · 1 quá hạn" and a percent (0–100) or null.
export function progress(r) {
  const total = int(r?.items);
  const done = int(r?.items_done);
  const overdue = int(r?.items_overdue);
  const percent = Number.isInteger(r?.percent) && r.percent >= 0 ? Math.min(r.percent, 100) : null;
  return { line: `Xong ${done}/${total} việc${overdue ? ` · ${overdue} quá hạn` : ""}`, percent, overdue: overdue > 0 };
}

// dd/mm/yyyy for an ISO day, "" otherwise.
export function vnDay(iso) {
  return typeof iso === "string" && DAY.test(iso) ? `${iso.slice(8, 10)}/${iso.slice(5, 7)}/${iso.slice(0, 4)}` : "";
}
