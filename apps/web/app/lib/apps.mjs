// ONE-114: department apps connected to ONE (Thiết lập › App kết nối). Checked here before anything reaches the API
// (the API is the authority, owner only). The key is shown once, on a page that is never cached.
import { field, uuid } from "./forms.mjs";

export const SCOPES = { "tasks.write": "Gửi việc chờ thành Việc trong ONE", "inquiries.read": "Đọc khách hỏi (không có tên, SĐT)" };
const DEPARTMENT = /^[a-z][a-z_]{0,29}$/;
const BASE_URL = /^https?:\/\/[A-Za-z0-9.-]+(:[0-9]{1,5})?$/;

export function baseUrl(raw) {
  if (typeof raw !== "string") return null;
  const url = raw.trim().replace(/\/+$/, "");
  return url.length <= 200 && BASE_URL.test(url) ? url : null;
}

// op -> [path, body, okCode] or null when the input is invalid.
export function appAction(f) {
  const op = f.get("op");
  if (op === "create") {
    const name = field(f, "name", 80);
    const department = f.get("department");
    const url = baseUrl(f.get("base_url"));
    const scopes = f.getAll("scopes").filter((s) => typeof s === "string" && Object.hasOwn(SCOPES, s));
    if (!name || typeof department !== "string" || !DEPARTMENT.test(department) || !url || scopes.length === 0) return null;
    return ["/org/apps", { name, department, base_url: url, scopes: [...new Set(scopes)] }, "app_created"];
  }
  if (op === "revoke") {
    const id = uuid(f, "app_id");
    return id ? [`/org/apps/${id}/revoke`, {}, "app_revoked"] : null;
  }
  return null;
}

// The link of a Việc that came from an app: only an absolute http(s) address is shown.
export function appLink(value) {
  if (typeof value !== "string" || value.length > 520) return null;
  try {
    const u = new URL(value);
    return (u.protocol === "https:" || u.protocol === "http:") && !u.username && !u.password ? u.toString() : null;
  } catch {
    return null;
  }
}

// Plain text shown once after connecting an app. Never cached, never put in a URL.
export function keyText(name, key) {
  return [
    `App kết nối: ${name}`,
    "",
    "Khóa của app (chỉ hiện MỘT lần, ONE không lưu khóa này):",
    key,
    "",
    "Dán vào file cấu hình của app, ví dụ:",
    `ONE_FEED_KEY=${key}`,
    "",
    "Mất khóa thì vào ONE › Thiết lập › App kết nối, ngắt app này rồi kết nối lại.",
    "",
  ].join("\n");
}
