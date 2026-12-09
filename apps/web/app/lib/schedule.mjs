// ONE-039 agent schedules: build the API body from the web form. Same names and limits as scheduler.py
// (the API is the authority and checks everything again).
import { careInput, engineeringInput, field, marketingInput, oneOf, operationsInput, productInput, strategyInput } from "./forms.mjs";

export const CADENCES = ["daily", "weekly", "monthly"];
export const PERIODS = ["yesterday", "last_7_days", "previous_month", "month_to_date"];
export const PERIOD_LABELS = { yesterday: "hôm qua", last_7_days: "7 ngày qua", previous_month: "tháng trước", month_to_date: "đầu tháng tới hôm nay" };
export const WEEKDAYS = [[1, "Thứ 2"], [2, "Thứ 3"], [3, "Thứ 4"], [4, "Thứ 5"], [5, "Thứ 6"], [6, "Thứ 7"], [7, "Chủ nhật"]];
export const OUTCOMES = {
  created: "đã tạo task", missed: "bỏ qua: trễ quá 12 giờ", creator_inactive: "tạm dừng: người tạo không còn quyền admin",
  agent_inactive: "bỏ qua: agent đang tạm dừng", previous_open: "bỏ qua: task lần trước chưa xong",
  budget: "bỏ qua: chưa có hoặc hết ngân sách", invalid_input: "bỏ qua: đầu vào không hợp lệ",
  conflict: "bỏ qua: mã task trùng với task không do lịch tạo",
};
export const PERIOD_ROLES = ["finance", "auditor"];
// The reminder the ONE organization needs each month (ADR-0004): import last month's AI cost into the books.
export const AI_COST_REMINDER = { kind: "reminder", title: "Nhập chi phí AI tháng {prev_month} vào sổ cái ONE", cadence: "monthly", month_day: 1, hour: 8, minute: 0 };

function intIn(form, name, low, high) {
  const raw = form.get(name);
  if (typeof raw !== "string" || !/^\d{1,4}$/.test(raw.trim())) return null;
  const n = Number(raw.trim());
  return n >= low && n <= high ? n : null;
}

function optionalInt(form, name, low, high) {
  const raw = form.get(name);
  if (raw === null || raw === "") return undefined;
  return intIn(form, name, low, high);
}

// "HH:MM" → [hour, minute]
export function clock(value) {
  if (typeof value !== "string" || !/^([01]\d|2[0-3]):[0-5]\d$/.test(value)) return null;
  return value.split(":").map(Number);
}

function when(form) {
  const cadence = oneOf(form, "cadence", CADENCES);
  const at = clock(form.get("time"));
  if (!cadence || !at) return null;
  const body = { cadence, hour: at[0], minute: at[1] };
  if (cadence === "weekly") {
    const weekday = intIn(form, "weekday", 1, 7);
    if (!weekday) return null;
    body.weekday = weekday;
  }
  if (cadence === "monthly") {
    const day = intIn(form, "month_day", 1, 28);
    if (!day) return null;
    body.month_day = day;
  }
  return body;
}

// Template input per agent role; dates are filled in by the scheduler when it fires.
function template(role, form) {
  if (role === "ceo") {
    const brief = form.get("brief");
    if (brief === "morning" || brief === "evening") return { input: { brief } };
  }
  if (role === "research" || role === "ceo") {
    const key = role === "research" ? "question" : "goal";
    const value = field(form, key);
    return value ? { input: { [key]: value } } : null;
  }
  if (PERIOD_ROLES.includes(role)) {
    const period = oneOf(form, "period", PERIODS);
    if (!period) return null;
    const question = form.get("question");
    if (question !== null && (typeof question !== "string" || question.length > 500)) return null;
    return { period, input: question && question.trim() ? { question: question.trim() } : {} };
  }
  if (role === "sales") {
    const input = {};
    for (const [name, low, high] of [["lead_days", 0, 60], ["default_cycle_days", 7, 730], ["max_customers", 1, 15]]) {
      const value = optionalInt(form, name, low, high);
      if (value === null) return null;
      if (value !== undefined) input[name] = value;
    }
    for (const [name, max] of [["offer", 200], ["note", 500]]) {
      const raw = form.get(name);
      if (raw === null || raw === "") continue;
      if (typeof raw !== "string" || raw.length > max) return null;
      if (raw.trim()) input[name] = raw.trim();
    }
    return { input };
  }
  // ONE-040: same fields as giving the task by hand; operations gets as_of from the scheduler.
  if (role === "marketing") {
    const input = marketingInput(form);
    return input ? { input } : null;
  }
  if (role === "operations") {
    const input = operationsInput(form, { asOf: false });
    return input ? { input } : null;
  }
  if (role === "customer_care") {
    const input = careInput(form);
    return input ? { input } : null;
  }
  // ONE-041: Strategy and Product get as_of from the scheduler.
  if (role === "strategy" || role === "product" || role === "engineering") {
    const input = role === "strategy" ? strategyInput(form, { asOf: false })
      : role === "product" ? productInput(form, { asOf: false }) : engineeringInput(form);
    return input ? { input } : null;
  }
  return null;
}

// Body of POST /org/schedules for an agent, or null when the form is invalid. `agent` comes from /org/agents.
export function scheduleBody(form, agent) {
  if (!agent || agent.status !== "active") return null;
  const title = field(form, "title", 200);
  const time = when(form);
  const input = template(agent.role_key, form);
  if (!title || !time || !input) return null;
  return { kind: "agent", agent_id: agent.id, title, ...time, ...input };
}
