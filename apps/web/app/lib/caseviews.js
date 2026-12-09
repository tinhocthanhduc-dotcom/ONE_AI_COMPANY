import { ROLE_LABELS } from "./forms.mjs";
import { text } from "./report.mjs";

// ONE-073: people and agents a case can be given to (value "user:<id>" or "agent:<id>").
export function AssigneeOptions({ people, agents }) {
  return (
    <>
      <option value="">(chưa giao)</option>
      <option value="auto">Tự chọn nhân viên của phòng (ít việc nhất)</option>
      {people.map((p) => <option key={p.id} value={`user:${p.id}`}>{text(p.name)} ({text(p.role)})</option>)}
      {agents.map((a) => <option key={a.id} value={`agent:${a.id}`}>Agent {ROLE_LABELS[a.role_key] || text(a.role_key)}</option>)}
    </>
  );
}
