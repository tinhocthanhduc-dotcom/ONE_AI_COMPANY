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

// Rows item_department_<n> / item_title_<n>, n = 0..rows-1. Empty titles are skipped; a title without a valid
// department (or the other way round with a title) makes the whole form invalid (null). ONE-189: a ticked
// item_brief_<n> asks for a draft brief to the marketing app, only on a Marketing row (else the form is invalid).
export function items(f, rows = MAX_ITEMS) {
  const out = [];
  for (let i = 0; i < rows; i += 1) {
    const title = f.get(`item_title_${i}`);
    if (title === null || (typeof title === "string" && title.trim() === "")) continue;
    const t = field(f, `item_title_${i}`, 200);
    const d = f.get(`item_department_${i}`);
    if (!t || typeof d !== "string" || !DEPARTMENT.test(d)) return null;
    const brief = f.get(`item_brief_${i}`) === "on";
    if (brief && d !== "marketing") return null;
    const ai = f.get(`item_ai_${i}`) === "on"; // ONE-211: the department's agent does it, another agent checks
    if (brief && ai) return null;
    out.push({ department: d, title: t, ...(brief ? { app_brief: true } : {}), ...(ai ? { ai: true } : {}) });
  }
  return out.length <= MAX_ITEMS ? out : null;
}

export const OPS = {
  create: (f) => {
    const title = field(f, "title", 200);
    const result = optional(f, "result", 2000);
    const due = f.get("due_on");
    const list = items(f);
    const ceo = f.get("ceo_plan") === "on"; // ONE-189: the CEO agent proposes the split (model cost)
    if (!title || result === null || typeof due !== "string" || !DAY.test(due) || !list || (list.length === 0 && !ceo)) return null;
    const body = { title, result, due_on: due, items: list };
    if (ceo) body.ceo_plan = true;
    return ["/org/requests", body, ceo ? "request_created_plan" : "request_created"];
  },
  plan: (f) => {
    const id = uuid(f, "request_id");
    return id ? [`/org/requests/${id}/plan`, {}, "request_plan"] : null;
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

const WORKING = new Set(["draft", "ready", "running", "review", "changes"]);
const PLAN_ITEM_KEYS = new Set(["department", "title", "why", "app_brief", "ai"]);

// ONE-189: the CEO agent's proposal on the request page. state: none (never asked), working, failed (the run ended
// without a proposal), used (Việc were added after it: no pre-fill, no double create), ready. Items keep only well-formed rows (department key, title, why, app_brief).
export function planView(plan) {
  if (!plan || typeof plan !== "object") return { state: "none", items: [], rationale: "" };
  const list = Array.isArray(plan.items) ? plan.items.filter((i) => i && typeof i === "object"
    && typeof i.department === "string" && DEPARTMENT.test(i.department) && typeof i.title === "string" && i.title.trim()
    && Object.keys(i).every((k) => PLAN_ITEM_KEYS.has(k))).slice(0, MAX_ITEMS) : [];
  const items = list.map((i) => ({ department: i.department, title: i.title.slice(0, 200),
    why: typeof i.why === "string" ? i.why : "", app_brief: i.app_brief === true && i.department === "marketing",
    ...(i.ai === true ? { ai: true } : {}) }));
  const rationale = typeof plan.rationale === "string" ? plan.rationale : "";
  if (WORKING.has(plan.state)) return { state: "working", items: [], rationale: "" };
  if (items.length === 0) return { state: "failed", items: [], rationale: "" };
  if (plan.used === true) return { state: "used", items: [], rationale }; // Việc already created after it
  return { state: "ready", items, rationale };
}
