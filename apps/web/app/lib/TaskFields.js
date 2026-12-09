// ONE-076/078: one form field from a taskform.mjs field spec (server component, no JS).
export function Field({ f, value, formats }) {
  const v = typeof value === "string" ? value : "";
  const hint = f.hint ? <small>{f.hint}</small> : null;
  if (f.type === "formats") {
    return (
      <fieldset className="field wide">
        <legend>{f.label}</legend>
        {Object.entries(f.options).map(([k, label]) => (
          <label key={k} className="check"><input type="checkbox" name="formats" value={k} defaultChecked={formats ? formats.includes(k) : true} /> {label}</label>
        ))}
      </fieldset>
    );
  }
  if (f.type === "select") {
    const first = Object.keys(f.options)[0];
    return (
      <label className="field">{f.label}
        <select name={f.name} defaultValue={v || first}>
          {Object.entries(f.options).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
        </select>{hint}
      </label>
    );
  }
  const common = { name: f.name, defaultValue: v, placeholder: f.placeholder || undefined, required: f.required || undefined };
  return (
    <label className={f.wide ? "field wide" : "field"}>{f.label}
      {f.type === "number" ? <input type="number" inputMode="numeric" min={f.min} max={f.max} {...common} />
        : f.type === "date" ? <input type="date" {...common} />
        : <input type="text" maxLength={f.max} {...common} />}
      {hint}
    </label>
  );
}
