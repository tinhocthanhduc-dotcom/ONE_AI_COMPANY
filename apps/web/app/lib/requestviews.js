// ONE-186: rows "department + Việc" shared by the new request form and the add / redo forms.
import { text } from "./report.mjs";
import { FORM_ROWS } from "./requests.mjs";

export function ItemRows({ departments, rows = FORM_ROWS }) {
  return (
    <fieldset>
      <legend>Việc cho từng phòng</legend>
      {Array.from({ length: rows }, (_, i) => (
        <p key={i}>
          <label>Phòng <select name={`item_department_${i}`} defaultValue="sales">{departments.map((d) => <option key={d.key} value={d.key}>{text(d.name)}</option>)}</select></label>{" "}
          <label>Việc <input name={`item_title_${i}`} maxLength={200} size={50} required={i === 0} /></label>
        </p>
      ))}
    </fieldset>
  );
}
