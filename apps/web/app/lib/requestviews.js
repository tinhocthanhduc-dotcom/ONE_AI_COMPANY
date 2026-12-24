// ONE-186: rows "department + Việc" shared by the new request form and the add / redo forms.
// ONE-189: `prefill` puts the CEO agent's proposal in the rows (the owner edits or clears them before creating);
// `briefApp` shows the "draft brief for the marketing app" tick box (Marketing rows only, checked by the API too).
import { text } from "./report.mjs";
import { FORM_ROWS, MAX_ITEMS } from "./requests.mjs";

export function ItemRows({ departments, rows = FORM_ROWS, prefill = [], briefApp = false, required = true }) {
  const count = Math.min(Math.max(rows, prefill.length), MAX_ITEMS);
  return (
    <fieldset>
      <legend>Việc cho từng phòng</legend>
      {Array.from({ length: count }, (_, i) => {
        const p = prefill[i] || {};
        return (
          <p key={i}>
            <label>Phòng <select name={`item_department_${i}`} defaultValue={p.department || "sales"}>{departments.map((d) => <option key={d.key} value={d.key}>{text(d.name)}</option>)}</select></label>{" "}
            <label>Việc <input name={`item_title_${i}`} maxLength={200} size={50} required={required && i === 0} defaultValue={p.title ? text(p.title) : undefined} /></label>
            {briefApp ? <>{" "}<label><input type="checkbox" name={`item_brief_${i}`} defaultChecked={p.app_brief === true} /> Brief nháp cho app Marketing</label></> : null}
            {" "}<label><input type="checkbox" name={`item_ai_${i}`} defaultChecked={p.ai === true} /> Để AI làm</label>
          </p>
        );
      })}
      <p><small>Để AI làm: agent của phòng làm, agent khác kiểm, sửa tối đa một lần. Chỉ chạy ở phòng đã bật AI làm thay; việc cần gọi, giao hàng hoặc chi tiền thì đừng tick.</small></p>
    </fieldset>
  );
}
