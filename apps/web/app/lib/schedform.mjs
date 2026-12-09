// ONE-078: "Thêm lịch" in two steps, like "Giao việc" (ONE-076). The fields are the agent's task fields
// without the dates the scheduler fills in (as_of; Finance/Auditor pick a period instead of from/to).
// Names and limits are the ones scheduleBody() in schedule.mjs reads.
import { PERIOD_LABELS, PERIOD_ROLES } from "./schedule.mjs";
import { agentSpecs } from "./taskform.mjs";

const PERIOD = { name: "period", label: "Kỳ dữ liệu", type: "select", options: PERIOD_LABELS };

// Suggested schedule per role: title, cadence and field values (only pre-fill the form).
const PRESETS = {
  sales: { title: "Nhắc khách sắp hết mực mỗi thứ Hai", cadence: "weekly", weekday: "1", time: "08:00", values: { lead_days: "7" } },
  customer_care: { title: "Soạn trả lời tin khách mỗi sáng", cadence: "daily", time: "08:30", values: {} },
  marketing: { title: "Soạn bài tuần mỗi thứ Hai", cadence: "weekly", weekday: "1", time: "09:00", values: { max_drafts: "2" } },
  operations: { title: "Kiểm kho mỗi thứ Hai", cadence: "weekly", weekday: "1", time: "07:30", values: {} },
  finance: { title: "Báo cáo doanh thu hôm qua", cadence: "daily", time: "08:00", values: { period: "yesterday" } },
  auditor: { title: "Soát số liệu tuần", cadence: "weekly", weekday: "1", time: "07:00", values: { period: "last_7_days" } },
  strategy: { title: "Mục tiêu tháng", cadence: "monthly", month_day: "1", time: "08:00", values: { horizon: "month" } },
  product: { title: "Đề xuất sản phẩm hằng tháng", cadence: "monthly", month_day: "2", time: "08:00", values: {} },
  ceo: { title: "CEO tóm tắt bản tin sáng", cadence: "daily", time: "08:00", values: { brief: "morning" } },
  engineering: { title: "Rà kỹ thuật hằng tháng", cadence: "monthly", month_day: "3", time: "08:00", values: {} },
};

export function scheduleSpec(role, today) {
  const spec = agentSpecs(today)[role];
  if (!spec) return null;
  let fields = spec.fields.filter((f) => f.name !== "as_of");
  if (PERIOD_ROLES.includes(role)) fields = [PERIOD, ...fields.filter((f) => f.name !== "from" && f.name !== "to")];
  return { name: spec.name, desc: spec.desc, fields, preset: PRESETS[role] || null };
}
