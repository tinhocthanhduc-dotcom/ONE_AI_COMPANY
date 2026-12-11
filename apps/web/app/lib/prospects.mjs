// ONE-100: businesses around the shop to call or visit. Checked before anything reaches the API (the API is the
// authority: the list with numbers is admin+, staff record results only on their own cases).
import { field, oneOf, uuid } from "./forms.mjs";

export const LIST_KINDS = { new_business: "DN mới thành lập", google_maps: "Danh sách từ Google Maps", other: "Danh sách khác" };
export const STATUSES = { new: "Chờ gọi", contacting: "Đang gọi/ghé", interested: "Quan tâm (đã thành khách hỏi)",
  not_interested: "Không quan tâm", unreachable: "Không liên lạc được", customer: "Đã là khách" };
export const RESULTS = { interested: "Quan tâm", not_interested: "Không quan tâm", unreachable: "Không liên lạc được" };
export const COLUMNS = ["name", "phone", "tax_code", "address", "district", "industry", "registered_on"];
const MAX_ROWS = 500;

function day(raw) {
  const v = (raw || "").trim();
  if (!v) return null;
  const iso = /^(\d{4})-(\d{2})-(\d{2})$/.exec(v);
  if (iso) return v;
  const vn = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(v);
  return vn ? `${vn[3]}-${vn[2].padStart(2, "0")}-${vn[1].padStart(2, "0")}` : undefined;
}

// Rows pasted from Excel (tab-separated; commas also accepted). Column order: COLUMNS. A first row whose name cell
// is "Tên" (header) is skipped. Returns null when there is nothing usable or more than MAX_ROWS rows.
export function parseRows(raw) {
  if (typeof raw !== "string") return null;
  const lines = raw.replace(/\r\n?/g, "\n").split("\n").map((l) => l.trim()).filter(Boolean);
  if (lines.length && /^tên\b/i.test(lines[0])) lines.shift();
  if (!lines.length || lines.length > MAX_ROWS) return null;
  const rows = [];
  for (const line of lines) {
    const cells = (line.includes("\t") ? line.split("\t") : line.split(",")).map((c) => c.trim());
    const row = {};
    COLUMNS.forEach((key, i) => { if (cells[i]) row[key] = cells[i].slice(0, key === "address" ? 400 : 150); });
    if (row.registered_on !== undefined) {
      const d = day(row.registered_on);
      if (d === undefined) delete row.registered_on; else row.registered_on = d;
    }
    if (!row.name) continue;
    rows.push(row);
  }
  return rows.length ? rows : null;
}

export const OPS = {
  import: (f) => {
    const kind = oneOf(f, "list_kind", Object.keys(LIST_KINDS));
    const name = f.get("list_name");
    const rows = parseRows(f.get("rows"));
    if (!kind || !rows || (name !== null && (typeof name !== "string" || name.length > 100))) return null;
    return ["/org/prospects/import", { list_kind: kind, list_name: (name || "").trim(), rows }, "prospects_imported"];
  },
  result: (f) => {
    const id = uuid(f, "prospect_id");
    const result = oneOf(f, "result", Object.keys(RESULTS));
    const raw = f.get("note");
    const note = raw === null || raw === "" ? "" : field(f, "note", 300);
    if (!id || !result || note === null) return null;
    if (result !== "interested" && !note) return null;
    return [`/org/prospects/${id}/result`, { result, note }, "prospect_result"];
  },
};

export function backTo(raw) {
  return raw === "/my" ? "/my" : "/prospects";
}
