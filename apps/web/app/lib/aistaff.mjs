// ONE-139: "AI làm thay" (owner only; the API is the authority). AI prepares messages from fixed templates; the owner
// sends them himself (phone/Zalo) and marks them sent. Nothing here sends anything outside ONE.
import { isUuid } from "./api.mjs";
import { field, oneOf, uuid } from "./forms.mjs";

export const DEPARTMENTS = ["finance", "sales", "customer_care", "marketing", "operations"];
export const MAX_DECIDE = 50;
export const MAX_BODY = 1500;

export const OPS = {
  department: (f) => {
    const department = oneOf(f, "department", DEPARTMENTS);
    const on = oneOf(f, "enabled", ["1", "0"]);
    if (!department || !on) return null;
    return ["/org/agent-staff/departments", { department, enabled: on === "1" }, on === "1" ? "ai_on" : "ai_off"];
  },
  decide: (f) => {
    const decision = oneOf(f, "decision", ["sent", "skip"]);
    const ids = f.getAll("id");
    if (!decision || ids.length === 0 || ids.length > MAX_DECIDE || !ids.every(isUuid) || new Set(ids).size !== ids.length) return null;
    return ["/org/agent-staff/drafts/decide", { ids, decision }, decision === "sent" ? "ai_sent" : "ai_skip"];
  },
  // ONE-146: the owner rewrites one message, or has AI write it again from today's data.
  edit: (f) => {
    const id = uuid(f, "draft");
    const body = field(f, "body", MAX_BODY);
    return id && body ? [`/org/agent-staff/drafts/${id}/edit`, { body }, "ai_edited"] : null;
  },
  redraft: (f) => {
    const id = uuid(f, "draft");
    return id ? [`/org/agent-staff/drafts/${id}/redraft`, {}, "ai_redrafted"] : null;
  },
};
