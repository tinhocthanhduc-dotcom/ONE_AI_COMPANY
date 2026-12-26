// Validation of web form input before anything reaches the API. Every function returns
// a plain value or null; route handlers turn null into ?error=input.
import { isUuid } from "./api.mjs";

export const AGENT_ROLES = ["research", "ceo", "finance", "auditor", "sales", "marketing", "operations", "strategy", "product", "engineering", "customer_care"];
// Approval types the web may decide: only those whose whole payload the page shows.
// ONE-025: must match model_catalog.MODEL_KEYS in the API (the API is the authority).
export const MODEL_KEYS = ["fake", "anthropic:claude-haiku-5-5", "anthropic:claude-sonnet-5-5", "openai:gpt-6-luna", "openai:gpt-6.2-sol", "local:openai-compatible"];
// ONE-042: the web shows every field of an e-mail (recipient, subject, body), so an owner can decide it here.
// ONE-046: a WordPress post (title, text, publish time) or its withdrawal is shown whole too.
export const WEB_DECIDABLE = ["ceo.subtask", "outbound.email", "outbound.wordpress", "outbound.facebook_page", "outbound.email_bulk",
  "outbound.facebook_message", "autonomy.rule"];

// ONE-138: Vietnamese names everywhere the owner sees an agent (role keys stay English in the API).
export const ROLE_LABELS = { research: "Nghiên cứu", ceo: "CEO", finance: "Tài chính", auditor: "Kiểm soát", sales: "Bán hàng", marketing: "Marketing", operations: "Kho",
  strategy: "Chiến lược", product: "Sản phẩm", engineering: "Kỹ thuật", customer_care: "Chăm sóc khách" };

// The first policy version: approvals (CEO subtasks) need one to exist. Content is fixed here.
export const DEFAULT_POLICY = { name: "default", created_via: "web", note: "Mọi task con của CEO và mọi hành động ra ngoài cần người duyệt." };

// Upper bound for one monthly budget entered on the web, in đồng; guards typos.
export const MAX_BUDGET = 1_000_000_000;

export function field(form, name, max = 500) {
  const value = form.get(name);
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed && trimmed.length <= max ? trimmed : null;
}

export function oneOf(form, name, allowed) {
  const value = form.get(name);
  return typeof value === "string" && allowed.includes(value) ? value : null;
}

export function uuid(form, name) {
  const value = form.get(name);
  return isUuid(value) ? value : null;
}

export function positiveInt(form, name, max = Number.MAX_SAFE_INTEGER) {
  const value = form.get(name);
  if (typeof value !== "string" || !/^\d{1,16}$/.test(value.trim())) return null;
  const n = Number(value.trim());
  return n >= 1 && n <= max ? n : null;
}

export function isoDate(value) {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const d = new Date(`${value}T00:00:00Z`);
  return Number.isNaN(d.getTime()) || d.toISOString().slice(0, 10) !== value ? null : value;
}

// Budget periods follow Vietnam time (ONE-006): first day of the current month there.
export function vnMonthStart(now = new Date()) {
  const vn = new Date(now.getTime() + 7 * 3600 * 1000);
  return `${vn.getUTCFullYear()}-${String(vn.getUTCMonth() + 1).padStart(2, "0")}-01`;
}

// "YYYY-MM" → { month, from, to } (whole calendar month), or null when invalid.
export function monthRange(value) {
  if (typeof value !== "string" || !/^\d{4}-(0[1-9]|1[0-2])$/.test(value)) return null;
  const [y, m] = value.split("-").map(Number);
  if (y < 2000 || y > 2100) return null;
  const last = new Date(Date.UTC(y, m, 0)).getUTCDate();
  return { month: value, from: `${value}-01`, to: `${value}-${String(last).padStart(2, "0")}` };
}

export function vnToday(now = new Date()) {
  return new Date(now.getTime() + 7 * 3600 * 1000).toISOString().slice(0, 10);
}

// Task input by agent role (see each agent's parse step in apps/api).
export function taskInput(role, form) {
  if (role === "research") {
    const question = field(form, "question");
    return question ? { question } : null;
  }
  if (role === "ceo") {
    // ONE-083: "brief" asks the CEO to summarize today's brief instead of splitting a goal.
    const brief = form.get("brief");
    if (brief === "morning" || brief === "evening") return { brief };
    const goal = field(form, "goal");
    return goal ? { goal } : null;
  }
  if (role === "finance" || role === "auditor") {
    const from = isoDate(form.get("from"));
    const to = isoDate(form.get("to"));
    if (!from || !to || from > to) return null;
    const question = form.get("question");
    if (question !== null && (typeof question !== "string" || question.length > 500)) return null;
    return question && question.trim() ? { from, to, question: question.trim() } : { from, to };
  }
  if (role === "sales") return salesInput(form);
  if (role === "marketing") return marketingInput(form);
  if (role === "operations") return operationsInput(form);
  if (role === "strategy") return strategyInput(form);
  if (role === "product") return productInput(form);
  if (role === "engineering") return engineeringInput(form);
  if (role === "customer_care") return careInput(form);
  return null;
}

// Optional whole numbers within limits: undefined when empty, null when invalid.
function optionalNumber(form, name, low, high) {
  const raw = form.get(name);
  if (raw === null || raw === "") return undefined;
  if (typeof raw !== "string" || !/^\d{1,4}$/.test(raw.trim())) return null;
  const value = Number(raw.trim());
  return value >= low && value <= high ? value : null;
}

function optionalText(form, name, max) {
  const raw = form.get(name);
  if (raw === null) return undefined;
  if (typeof raw !== "string" || raw.trim().length > max) return null;
  return raw.trim() || undefined;
}

// ONE-040 Marketing: same names and limits as marketing_agent.parse_input in the API (the API is the authority).
export const MARKETING_FORMATS = { blog: "Bài website (SEO)", social: "Bài mạng xã hội" };

export function marketingInput(form) {
  const input = {};
  const formats = form.getAll("formats");
  if (formats.length) {
    if (formats.some((f) => !(f in MARKETING_FORMATS)) || new Set(formats).size !== formats.length) return null;
    input.formats = Object.keys(MARKETING_FORMATS).filter((f) => formats.includes(f));
  }
  for (const [name, low, high] of [["max_drafts", 1, 5], ["product_days", 7, 365]]) {
    const value = optionalNumber(form, name, low, high);
    if (value === null) return null;
    if (value !== undefined) input[name] = value;
  }
  if ((input.formats?.length ?? 2) > (input.max_drafts ?? 2)) return null;
  const keywords = optionalText(form, "keywords", 700);
  if (keywords === null) return null;
  if (keywords !== undefined) {
    const list = keywords.split(",").map((k) => k.trim()).filter(Boolean);
    if (list.length > 10 || list.some((k) => k.length > 60)) return null;
    if (list.length) input.keywords = list;
  }
  const top = form.get("use_top_products");
  if (top !== null && top !== "") {
    if (top !== "yes" && top !== "no") return null;
    input.use_top_products = top === "yes";
  }
  for (const [name, max] of [["topic", 300], ["note", 500]]) {
    const value = optionalText(form, name, max);
    if (value === null) return null;
    if (value !== undefined) input[name] = value;
  }
  return input;
}

// ONE-040 Operations: same names and limits as operations_agent.parse_input in the API.
export const OPERATIONS_NUMBERS = [["sales_days", 7, 365], ["cover_days", 1, 180], ["target_days", 1, 365], ["slow_days", 14, 730], ["max_items", 1, 30]];

export function operationsInput(form, { asOf = true } = {}) {
  const input = {};
  if (asOf) {
    const raw = form.get("as_of");
    if (raw !== null && raw !== "") {
      const day = isoDate(raw);
      if (!day) return null;
      input.as_of = day;
    }
  }
  for (const [name, low, high] of OPERATIONS_NUMBERS) {
    const value = optionalNumber(form, name, low, high);
    if (value === null) return null;
    if (value !== undefined) input[name] = value;
  }
  if ((input.target_days ?? 30) < (input.cover_days ?? 14)) return null;
  const note = optionalText(form, "note", 500);
  if (note === null) return null;
  if (note !== undefined) input.note = note;
  return input;
}

// ONE-041 Strategy, Product, Engineering: same names and limits as each agent's parse_input in the API.
export const STRATEGY_HORIZONS = { month: "Tháng này", quarter: "Quý này" };
// ONE-083: what the CEO agent does; "" splits the goal into subtasks.
export const CEO_MODES = { "": "Chia mục tiêu thành việc cho các phòng", morning: "Tóm tắt bản tin sáng", evening: "Tóm tắt chốt ngày" };

function optionalAsOf(form, input) {
  const raw = form.get("as_of");
  if (raw === null || raw === "") return true;
  const day = isoDate(raw);
  if (!day) return false;
  input.as_of = day;
  return true;
}

function numbersAndFocus(form, input, numbers) {
  for (const [name, low, high] of numbers) {
    const value = optionalNumber(form, name, low, high);
    if (value === null) return null;
    if (value !== undefined) input[name] = value;
  }
  const focus = optionalText(form, "focus", 500);
  if (focus === null) return null;
  if (focus !== undefined) input.focus = focus;
  return input;
}

export function strategyInput(form, { asOf = true } = {}) {
  const input = {};
  if (asOf && !optionalAsOf(form, input)) return null;
  const horizon = form.get("horizon");
  if (horizon !== null && horizon !== "") {
    if (!(horizon in STRATEGY_HORIZONS)) return null;
    input.horizon = horizon;
  }
  return numbersAndFocus(form, input, [["lookback_months", 1, 12], ["max_goals", 1, 5]]);
}

export function productInput(form, { asOf = true } = {}) {
  const input = {};
  if (asOf && !optionalAsOf(form, input)) return null;
  return numbersAndFocus(form, input, [["review_days", 30, 365], ["max_ideas", 1, 10]]);
}

// ONE-054 Customer Care: same names and limits as customer_care_agent.parse_input in the API.
export function careInput(form) {
  const input = {};
  const value = optionalNumber(form, "max_tickets", 1, 30);
  if (value === null) return null;
  if (value !== undefined) input.max_tickets = value;
  const reviews = optionalNumber(form, "max_reviews", 0, 30);
  if (reviews === null) return null;
  if (reviews !== undefined) input.max_reviews = reviews;
  const chats = optionalNumber(form, "max_chats", 0, 30);
  if (chats === null) return null;
  if (chats !== undefined) input.max_chats = chats;
  const note = optionalText(form, "note", 500);
  if (note === null) return null;
  if (note !== undefined) input.note = note;
  return input;
}

export function engineeringInput(form) {
  return numbersAndFocus(form, {}, [["review_days", 7, 365], ["max_ideas", 1, 10]]);
}

// ONE-037 Sales: same names and limits as sales_agent.parse_input in the API (the API is the authority).
const SALES_NUMBERS = [["lead_days", 0, 60], ["default_cycle_days", 7, 730], ["max_customers", 1, 15]];

function salesInput(form) {
  const input = {};
  const asOf = form.get("as_of");
  if (asOf !== null && asOf !== "") {
    const day = isoDate(asOf);
    if (!day) return null;
    input.as_of = day;
  }
  for (const [name, low, high] of SALES_NUMBERS) {
    const raw = form.get(name);
    if (raw === null || raw === "") continue;
    if (typeof raw !== "string" || !/^\d{1,4}$/.test(raw.trim())) return null;
    const value = Number(raw.trim());
    if (value < low || value > high) return null;
    input[name] = value;
  }
  for (const [name, max] of [["offer", 200], ["note", 500]]) {
    const raw = form.get(name);
    if (raw === null) continue;
    if (typeof raw !== "string" || raw.trim().length > max) return null;
    if (raw.trim()) input[name] = raw.trim();
  }
  return input;
}

// ONE-033 business profile: same fields and limits as business_profile.ProfileDocument in the API.
export const PROFILE_FIELDS = [
  ["name", "Tên doanh nghiệp", 200], ["industry", "Ngành nghề", 200], ["offerings", "Sản phẩm, dịch vụ chính", 1000],
  ["target_customers", "Khách hàng mục tiêu", 1000], ["region", "Khu vực", 200], ["tone", "Giọng văn", 300], ["notes", "Ghi chú", 2000],
  // ONE-119: not sent to models; the API accepts only an http(s) page without query.
  ["quote_url", "Trang tạo báo giá của phần mềm bán hàng (nút \"Tạo báo giá\" ở Khách hỏi mở trang này)", 300],
];

// ONE-166: how the business sells (business_profile.sales_model in the API). "" = every page of ONE.
export const SALES_MODELS = [["", "Cửa hàng / văn phòng có phần mềm bán hàng (đủ chức năng)"],
  ["marketplace", "Chỉ bán trên sàn Shopee / TikTok Shop (ẩn chức năng không cần)"]];

// Form → profile document, or null when a field is too long or not text. Empty fields become "".
export function profileDocument(form) {
  const doc = { currency: "VND", timezone: "Asia/Ho_Chi_Minh" };
  const model = form.get("sales_model");
  if (model !== null && !SALES_MODELS.some(([value]) => value === model)) return null;
  doc.sales_model = model || "";
  for (const [name, , max] of PROFILE_FIELDS) {
    const value = form.get(name);
    if (value === null) { doc[name] = ""; continue; }
    if (typeof value !== "string") return null;
    const trimmed = value.trim();
    if (trimmed.length > max) return null;
    doc[name] = trimmed;
  }
  return doc;
}

// ONE-035: data sources. Must match data_sources.FIELDS in the API (the API is the authority).
// [field, label, required]
export const SOURCE_ENTITIES = {
  products: { label: "Sản phẩm", fields: [["external_id", "Mã sản phẩm", true], ["name", "Tên", true], ["code", "Mã hàng (SKU)", false],
    ["category", "Nhóm hàng", false], ["unit", "Đơn vị tính", false], ["price", "Giá bán", false], ["cost", "Giá vốn", false], ["status", "Trạng thái", false]] },
  customers: { label: "Khách hàng", fields: [["external_id", "Mã khách", true], ["display_name", "Tên hiển thị", true], ["code", "Mã phụ", false],
    ["segment", "Nhóm khách", false], ["province", "Tỉnh/thành", false],
    // ONE-099: only a keyed hash is kept, to find the first order of a person who asked (the number is dropped).
    ["phone", "SĐT (chỉ để ghép khách hỏi, không lưu số)", false], ["tax_code", "MST (chỉ để ghép khách hỏi, không lưu số)", false]] },
  orders: { label: "Đơn hàng", fields: [["external_id", "Số đơn", true], ["ordered_at", "Ngày đặt", true], ["total", "Tổng tiền", true],
    ["customer_external_id", "Mã khách", false], ["status", "Trạng thái", false], ["discount", "Giảm giá", false], ["channel", "Kênh bán", false],
    ["campaign", "Ghi chú (chỉ lấy mã chiến dịch ONE-…)", false], ["one_ref", "Mã khách hỏi ONE (ONE-XXXXXXXX)", false],
    ["seller", "Mã người bán (nhân viên)", false]] },
  order_lines: { label: "Dòng đơn hàng", fields: [["external_id", "Mã dòng", true], ["order_external_id", "Số đơn", true], ["quantity", "Số lượng", true],
    ["unit_price", "Đơn giá", true], ["line_total", "Thành tiền", true], ["product_external_id", "Mã sản phẩm", false]] },
  inventory: { label: "Tồn kho", fields: [["external_id", "Mã dòng tồn", true], ["quantity", "Số lượng", true], ["product_external_id", "Mã sản phẩm", false],
    ["warehouse", "Kho", false], ["snapshot_at", "Ngày chốt", false], ["reserved", "Đang giữ cho đơn", false], ["min_level", "Mức tồn tối thiểu", false]] },
  receivables: { label: "Công nợ", fields: [["external_id", "Mã khoản nợ", true], ["amount", "Số tiền", true], ["customer_external_id", "Mã khách", false],
    ["paid", "Đã trả", false], ["due_date", "Hạn trả", false], ["status", "Trạng thái", false],
    ["source_type", "Nợ của (order/service_ticket/opening_debt)", false], ["source_external_id", "Mã chứng từ nợ", false]] },
  // ONE-119: quotes of the sales software, with the code of the ONE inquiry they answer.
  quotes: { label: "Báo giá", fields: [["external_id", "Mã báo giá", true], ["quoted_at", "Ngày báo giá", true], ["total", "Tổng tiền", true],
    ["customer_external_id", "Mã khách", false], ["number", "Số báo giá", false], ["status", "Trạng thái (draft/sent/accepted/rejected/cancelled)", false],
    ["one_ref", "Mã khách hỏi ONE (ONE-XXXXXXXX)", false]] },
  receipts: { label: "Báo thu (tiền khách trả)", fields: [["external_id", "Mã phiếu", true], ["date", "Ngày thu", true], ["amount", "Số tiền", true],
    ["number", "Số phiếu", false], ["customer_external_id", "Mã khách", false], ["status", "Trạng thái (pending/confirmed/rejected/cancelled)", false],
    ["method", "Hình thức (cash/bank_transfer)", false], ["source_type", "Thu cho (order/service_ticket/opening_debt)", false],
    ["source_external_id", "Mã chứng từ được thu", false], ["decided_at", "Lúc xác nhận", false]] },
  service_tickets: { label: "Phiếu dịch vụ", fields: [["external_id", "Mã phiếu", true], ["opened_at", "Ngày nhận", true],
    ["number", "Số phiếu", false], ["customer_external_id", "Mã khách", false], ["kind", "Loại", false],
    ["status", "Trạng thái (open/completed/failed/cancelled)", false], ["priced_at", "Ngày báo giá", false],
    ["completed_at", "Ngày xong", false], ["total", "Tiền chưa VAT", false], ["vat_total", "Tiền VAT", false],
    ["receivable", "Phải thu", false]] },
};
const HEADER_TEXT = /^[^\u0000-\u001f\u007f\u0085\u00a0\u2028\u2029]{1,100}$/;

function mappingOf(form, entity) {
  const mapping = {};
  for (const [key, , required] of SOURCE_ENTITIES[entity].fields) {
    const raw = form.get(`col_${key}`);
    if (raw !== null && typeof raw !== "string") return null;
    const column = (raw || "").trim();
    if (!column) { if (required) return null; continue; }
    if (!HEADER_TEXT.test(column)) return null;
    mapping[key] = column;
  }
  return mapping;
}

// Spreadsheet id from a pasted Google Sheets link or a bare id (same rule as the API).
export function spreadsheetId(value) {
  if (typeof value !== "string") return null;
  const raw = value.trim();
  const fromUrl = /^https:\/\/docs\.google\.com\/spreadsheets\/d\/([A-Za-z0-9_-]{20,100})(?:[/?#].*)?$/.exec(raw);
  const id = fromUrl ? fromUrl[1] : raw;
  return /^[A-Za-z0-9_-]{20,100}$/.test(id) ? id : null;
}

// A Google Sheets source: spreadsheet, data sheet (required), header row, column mapping.
export function googleSource(form) {
  const entity = oneOf(form, "entity", Object.keys(SOURCE_ENTITIES));
  const name = field(form, "name", 100);
  const id = spreadsheetId(form.get("spreadsheet"));
  const sheet = field(form, "sheet", 100);
  const row = form.get("header_row");
  const headerRow = typeof row === "string" && /^\d{1,2}$/.test(row.trim()) ? Number(row.trim()) : null;
  if (!entity || !name || !HEADER_TEXT.test(name) || !id || !sheet || !HEADER_TEXT.test(sheet) || sheet === "ONE_VERIFY") return null;
  if (headerRow === null || headerRow < 1 || headerRow > 20) return null;
  const mapping = mappingOf(form, entity);
  if (!mapping) return null;
  return { kind: "google_sheets", entity, name, source_ref: id, config: { sheet, header_row: headerRow }, mapping };
}

// An Excel/CSV source: entity, name, optional sheet, and the column header for each mapped field.
export function uploadSource(form) {
  const entity = oneOf(form, "entity", Object.keys(SOURCE_ENTITIES));
  const name = field(form, "name", 100);
  if (!entity || !name || !HEADER_TEXT.test(name)) return null;
  const mapping = mappingOf(form, entity);
  if (!mapping) return null;
  const sheetRaw = form.get("sheet");
  if (sheetRaw !== null && typeof sheetRaw !== "string") return null;
  const sheet = (sheetRaw || "").trim();
  if (sheet && (!HEADER_TEXT.test(sheet) || sheet === "ONE_VERIFY")) return null;
  return { kind: "xlsx_upload", entity, name, source_ref: null, config: sheet ? { sheet } : {}, mapping };
}

// ONE-166: order exports of the marketplaces; the API reads their columns itself (data_sources / marketplace_files).
export const MARKETPLACE_TEMPLATES = { shopee_orders: "Shopee", tiktok_orders: "TikTok Shop" };
const SOURCE_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export function marketplaceSource(form) {
  const template = oneOf(form, "template", Object.keys(MARKETPLACE_TEMPLATES));
  if (!template) return null;
  return { kind: "xlsx_upload", entity: "orders", name: `Đơn ${MARKETPLACE_TEMPLATES[template]}`, source_ref: null, config: { template } };
}

// The live source that already takes this marketplace's file, or null (the list is GET /org/data-sources).
export function marketplaceSourceId(list, template) {
  if (!Array.isArray(list)) return null;
  const found = list.find((s) => s && s.kind === "xlsx_upload" && s.status !== "deleted" && s.config?.template === template
    && typeof s.id === "string" && SOURCE_ID.test(s.id));
  return found ? found.id : null;
}

// The uploaded file from a form, as bytes, or null when missing, empty or over the limit.
export async function uploadedFile(form, max) {
  const file = form.get("file");
  if (!file || typeof file === "string" || typeof file.arrayBuffer !== "function") return null;
  if (file.size < 1 || file.size > max) return null;
  return new Uint8Array(await file.arrayBuffer());
}

// ONE-047: a Google Search Console property: https://site/ (URL prefix) or sc-domain:site (domain).
const GSC_PROPERTY = /^(https?:\/\/[a-z0-9.-]{3,253}\/([A-Za-z0-9._~-]+\/)*|sc-domain:[a-z0-9.-]{3,253})$/;

export function gscProperty(value) {
  if (typeof value !== "string") return null;
  let v = value.trim();
  if (/^https?:\/\//i.test(v)) {
    v = v.replace(/^(https?:\/\/)([^/]+)/i, (_m, scheme, host) => scheme.toLowerCase() + host.toLowerCase());
    if (!v.endsWith("/")) v += "/";
  } else if (/^sc-domain:/i.test(v)) {
    v = v.toLowerCase();
  }
  if (v.length > 200 || !GSC_PROPERTY.test(v)) return null;
  const host = v.startsWith("sc-domain:") ? v.slice(10) : v.split("/")[2];
  return /\.[a-z]+$/.test(host) && !host.includes("..") ? v : null;
}

export function gscSource(form) {
  const name = field(form, "name", 100);
  const property = gscProperty(form.get("property"));
  if (!name || !HEADER_TEXT.test(name) || !property) return null;
  return { kind: "gsc", entity: "search_terms", name, source_ref: property };
}

// ONE-048: KiotViet shop (read only). The key pair is sent once to the API, which seals it for sync.
export const KIOTVIET_ENTITIES = {
  products: "Sản phẩm",
  inventory: "Tồn kho theo chi nhánh",
  customers: "Khách hàng (mã + tên)",
  orders: "Hóa đơn 90 ngày + dòng hàng",
  receivables: "Công nợ khách",
};
const KIOTVIET_RETAILER = /^[a-z0-9][a-z0-9-]{1,63}$/;
const KIOTVIET_ID = /^[A-Za-z0-9-]{8,100}$/;
const KIOTVIET_SECRET = /^[A-Za-z0-9._~+/=-]{8,200}$/;

export function kiotvietSource(form) {
  const name = field(form, "name", 100);
  const entity = form.get("entity");
  const retailer = String(form.get("retailer") || "").trim().toLowerCase();
  const id = String(form.get("client_id") || "").trim();
  const secret = String(form.get("client_secret") || "").trim();
  if (!name || !HEADER_TEXT.test(name) || !Object.hasOwn(KIOTVIET_ENTITIES, entity)) return null;
  if (!KIOTVIET_RETAILER.test(retailer) || !KIOTVIET_ID.test(id) || !KIOTVIET_SECRET.test(secret)) return null;
  return { kind: "kiotviet", entity, name, config: { retailer }, secret: `${id}:${secret}` };
}

// ONE-048 PR2: Sapo store (read only, private app with "Chỉ đọc" access). Same limits as sapo.py.
export const SAPO_ENTITIES = {
  products: "Sản phẩm (theo phiên bản)",
  inventory: "Tồn kho",
  customers: "Khách hàng (chỉ tên)",
  orders: "Đơn hàng 90 ngày + dòng hàng",
};
const SAPO_STORE = /^[a-z0-9][a-z0-9-]{1,62}$/;
const SAPO_PART = /^[A-Za-z0-9]{16,64}$/;

export function sapoSource(form) {
  const name = field(form, "name", 100);
  const entity = form.get("entity");
  let store = String(form.get("store") || "").trim().toLowerCase();
  if (store.endsWith(".mysapo.net")) store = store.slice(0, -".mysapo.net".length);
  const key = String(form.get("api_key") || "").trim();
  const secret = String(form.get("api_secret") || "").trim();
  if (!name || !HEADER_TEXT.test(name) || !Object.hasOwn(SAPO_ENTITIES, entity)) return null;
  if (!SAPO_STORE.test(store) || !SAPO_PART.test(key) || !SAPO_PART.test(secret)) return null;
  return { kind: "sapo", entity, name, config: { store }, secret: `${key}:${secret}` };
}

// ONE-067: read-only PostgreSQL source (views one_export.<entity>, a role that may only SELECT). Same limits as pg_source.py.
export const POSTGRES_ENTITIES = {
  products: "Sản phẩm (one_export.products)",
  customers: "Khách hàng (one_export.customers)",
  orders: "Đơn bán (one_export.orders)",
  order_lines: "Dòng đơn bán (one_export.order_lines)",
  inventory: "Tồn kho (one_export.inventory)",
  receivables: "Công nợ (one_export.receivables)",
  quotes: "Báo giá (one_export.quotes)",
};
const PG_HOST = /^[a-z0-9](?:[a-z0-9._-]{0,251}[a-z0-9])?$/;
const PG_DATABASE = /^[A-Za-z0-9_-]{1,63}$/;
const PG_ROLE = /^[a-z_][a-z0-9_]{0,62}$/;
const PG_PASSWORD = /^[\x21-\x7e]{8,200}$/;
const PG_RESERVED = new Set(["localhost", "db", "api", "web", "worker", "sync", "migrate"]);

// ONE-208: one new key for every source on the same app gate. Same key shape as thanhduc_api.KEY in the API.
const APP_KEY = /^tdai_[A-Za-z0-9_-]{20,200}$/;

export function appKey(form) {
  const host = String(form.get("host") || "");
  const portText = String(form.get("port") || "");
  const secret = String(form.get("secret") || "").trim();
  if (!PG_HOST.test(host) || !/^\d{1,5}$/.test(portText) || !APP_KEY.test(secret)) return null;
  return { host, port: Number(portText), secret };
}

// The app gates among the listed sources, each with its number of sources and of refused keys.
export function appGates(sources) {
  const gates = new Map();
  for (const s of sources) {
    if (s?.kind !== "thanhduc_api" || typeof s.config?.host !== "string" || !Number.isInteger(s.config?.port)) continue;
    const key = `${s.config.host}:${s.config.port}`;
    const gate = gates.get(key) || { key, host: s.config.host, port: s.config.port, sources: 0, rejected: 0 };
    gate.sources += 1;
    if (s.last_run?.status === "failed" && s.last_run?.error_code === "provider_auth_failed") gate.rejected += 1;
    gates.set(key, gate);
  }
  return [...gates.values()];
}

export function postgresSource(form) {
  const name = field(form, "name", 100);
  const entity = form.get("entity");
  const host = String(form.get("host") || "").trim().toLowerCase().replace(/\.$/, "");
  const portText = String(form.get("port") || "").trim();
  const port = /^\d{1,5}$/.test(portText) ? Number(portText) : 0;
  const database = String(form.get("database") || "").trim();
  const role = String(form.get("role") || "").trim();
  const password = String(form.get("password") || "");
  if (!name || !HEADER_TEXT.test(name) || !Object.hasOwn(POSTGRES_ENTITIES, entity)) return null;
  if (!PG_HOST.test(host) || host.includes("..") || PG_RESERVED.has(host) || port < 1 || port > 65535) return null;
  if (!PG_DATABASE.test(database) || !PG_ROLE.test(role) || !PG_PASSWORD.test(password)) return null;
  return { kind: "postgres_ro", entity, name, config: { host, port, database }, secret: `${role}:${password}` };
}

// ONE-050 PR2: Facebook Page read source (post engagement). The Page's own token, sealed by the API with
// the source key; only the sync service opens it (separate from the posting connection).
const FB_PAGE_ID = /^\d{5,25}$/;
const FB_TOKEN = /^[A-Za-z0-9_-]{40,500}$/;
// ONE-055: Google Business Profile reviews (read only). The customer's own OAuth client + a manager's refresh token.
const GBP_ID = /^\d{1,30}$/;
const GBP_CLIENT_ID = /^\d{5,30}-[a-z0-9]{10,64}\.apps\.googleusercontent\.com$/;
const GBP_CLIENT_SECRET = /^[A-Za-z0-9_-]{10,100}$/;
const GBP_REFRESH = /^[A-Za-z0-9/._-]{20,512}$/;

export function googleBusinessSource(form) {
  const name = field(form, "name", 100);
  const account = String(form.get("account_id") || "").trim();
  const location = String(form.get("location_id") || "").trim();
  const clientId = String(form.get("client_id") || "").trim();
  const clientSecret = String(form.get("client_secret") || "").trim();
  const refresh = String(form.get("refresh_token") || "").trim();
  if (!name || !HEADER_TEXT.test(name) || !GBP_ID.test(account) || !GBP_ID.test(location) || !GBP_CLIENT_ID.test(clientId)
      || !GBP_CLIENT_SECRET.test(clientSecret) || !GBP_REFRESH.test(refresh)) return null;
  return { kind: "google_business", entity: "reviews", name, source_ref: `accounts/${account}/locations/${location}`,
    secret: JSON.stringify({ client_id: clientId, client_secret: clientSecret, refresh_token: refresh }) };
}

// ONE-066: Messenger conversations of the Page, read with the Page's own token (pages_messaging).
export function messengerSource(form) {
  const name = field(form, "name", 100);
  const pageId = String(form.get("page_id") || "").trim();
  const token = String(form.get("access_token") || "").trim();
  if (!name || !HEADER_TEXT.test(name) || !FB_PAGE_ID.test(pageId) || !FB_TOKEN.test(token)) return null;
  return { kind: "facebook_messenger", entity: "conversations", name, config: { page_id: pageId }, secret: token };
}

export function facebookSource(form) {
  const name = field(form, "name", 100);
  const pageId = String(form.get("page_id") || "").trim();
  const token = String(form.get("access_token") || "").trim();
  if (!name || !HEADER_TEXT.test(name) || !FB_PAGE_ID.test(pageId) || !FB_TOKEN.test(token)) return null;
  return { kind: "facebook_page", entity: "post_metrics", name, config: { page_id: pageId }, secret: token };
}

