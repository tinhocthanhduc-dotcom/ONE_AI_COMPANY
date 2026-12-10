// ONE-087 (ADR-0007 C07): recurring ink plans. ONE suggests them from the order history; the owner confirms each
// once, sets the cycle, pauses or dismisses it. Checked here before anything reaches the API (the authority).
import { uuid } from "./forms.mjs";

export const PLAN_STATUS = { suggested: "Đề xuất", active: "Đang chạy", paused: "Tạm dừng", dismissed: "Đã bỏ" };
export const FILTERS = { open: "Chưa bỏ", suggested: "Đề xuất", active: "Đang chạy", paused: "Tạm dừng", dismissed: "Đã bỏ", all: "Tất cả" };
const SET = ["active", "paused", "dismissed"];

export function planChange(f) {
  if (f.get("op") === "infer") return ["/org/recurring-plans/infer", {}, "plans_inferred"];
  const id = uuid(f, "plan_id");
  if (!id) return null;
  const body = {};
  const status = f.get("status");
  if (typeof status === "string" && status !== "") {
    if (!SET.includes(status)) return null;
    body.status = status;
  }
  const raw = String(f.get("cycle_days") ?? "").trim();
  if (raw !== "") {
    if (!/^\d{1,3}$/.test(raw) || Number(raw) < 3 || Number(raw) > 365) return null;
    body.cycle_days = Number(raw);
  }
  return Object.keys(body).length ? [`/org/recurring-plans/${id}`, body, "plan_saved"] : null;
}

export function filterOf(value) {
  return typeof value === "string" && Object.hasOwn(FILTERS, value) ? value : "open";
}
