import Link from "next/link";
import { randomUUID } from "node:crypto";
import { isUuid } from "../../lib/api.mjs";
import { Nav, Notice } from "../../lib/messages.js";
import { ROLE_LABELS } from "../../lib/forms.mjs";
import { text } from "../../lib/report.mjs";
import { load } from "../../lib/session.js";
import { AGENT_ORDER, agentSpecs, formValues, tplParam } from "../../lib/taskform.mjs";

export const dynamic = "force-dynamic";

// ONE-076: step 1 = pick an agent (cards), step 2 = only that agent's fields, with ready-made templates.
export default async function NewTask({ searchParams }) {
  const { ok, error, agent: agentParam, tpl } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const canGive = role === "operator" || role === "admin" || role === "owner"; // POST /org/tasks is operator+
  if (!canGive) {
    return (
      <main>
        <Nav role={role} ledger={me.body?.ledger === true} />
        <h1>Giao việc cho agent</h1>
        <p className="empty">Tài khoản của anh/chị chỉ có quyền xem, không giao việc được. <Link href="/tasks">Xem việc đã giao</Link></p>
      </main>
    );
  }
  const agents = await load("/org/agents");
  const specs = agentSpecs();
  const rows = agents.status === 200 && Array.isArray(agents.body)
    ? agents.body.filter((a) => a?.status === "active" && isUuid(a?.id))
      .sort((a, b) => (AGENT_ORDER.indexOf(a.role_key) + 1 || 99) - (AGENT_ORDER.indexOf(b.role_key) + 1 || 99))
    : [];
  const roleCount = rows.reduce((m, a) => m.set(a.role_key, (m.get(a.role_key) || 0) + 1), new Map());
  const chosen = isUuid(agentParam) ? rows.find((a) => a.id === agentParam) : null;
  const spec = chosen ? specs[chosen.role_key] : null;
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <h1>Giao việc cho agent</h1>
      <p className="lede">Agent chỉ soạn nháp và đề xuất. Không agent nào tự gửi, đăng bài hay đặt hàng: anh/chị xem ở mục Chờ duyệt rồi mới làm.</p>
      <Notice ok={ok} error={error} />
      {agents.status !== 200 ? <p role="alert">Không tải được danh sách agent (mã {agents.status}).</p> : null}
      {agents.status === 200 && rows.length === 0 ? <p className="empty">Chưa có agent đang hoạt động. <Link href="/agents">Tạo agent</Link></p> : null}

      {!chosen && rows.length > 0 ? (
        <section aria-labelledby="step1">
          <h2 id="step1">Bước 1. Chọn agent</h2>
          {agentParam ? <p role="alert">Agent này không còn hoạt động, chọn agent khác.</p> : null}
          <div className="agent-grid">
            {rows.map((a) => {
              const s = specs[a.role_key];
              return (
                <Link key={a.id} href={`/tasks/new?agent=${a.id}`} className="agent-card">
                  <span className="agent-name">{s?.name || ROLE_LABELS[a.role_key] || text(a.role_key)}{roleCount.get(a.role_key) > 1 ? ` · ${text(a.id).slice(0, 8)}` : ""}</span>
                  <span className="agent-desc">{s?.desc || "Agent của tổ chức."}</span>
                </Link>
              );
            })}
          </div>
        </section>
      ) : null}

      {chosen && !spec ? <p role="alert">Chưa có mẫu giao việc cho loại agent này. <Link href="/tasks/new">Chọn agent khác</Link></p> : null}
      {chosen && spec ? <Step2 agent={chosen} spec={spec} tpl={tplParam(tpl)} multiple={roleCount.get(chosen.role_key) > 1} /> : null}
    </main>
  );
}

function Step2({ agent, spec, tpl, multiple }) {
  const { title, values } = formValues(spec, tpl);
  const formats = Array.isArray(values.formats) ? values.formats : null;
  // key = template, so picking another template re-renders the form with its values.
  return (
    <section aria-labelledby="step2" className="panel step2" key={`${agent.id}-${tpl}`}>
      <div className="panel-head">
        <h2 id="step2">Bước 2. Việc cho {spec.name}{multiple ? ` · ${text(agent.id).slice(0, 8)}` : ""}</h2>
        <Link href="/tasks/new">Đổi agent</Link>
      </div>
      <p className="muted">{spec.desc}</p>
      {spec.templates.length ? (
        <nav aria-label="Mẫu có sẵn" className="chips">
          <span className="muted">Mẫu có sẵn:</span>
          {spec.templates.map((t, i) => (
            <Link key={t.label} href={`/tasks/new?agent=${agent.id}&tpl=${i}`} className="chip" aria-current={i === tpl ? "true" : undefined}>{t.label}</Link>
          ))}
        </nav>
      ) : null}
      <form method="post" action="/actions/task-create" className="stack">
        <input type="hidden" name="key" value={randomUUID()} />
        <input type="hidden" name="agent_id" value={agent.id} />
        <label className="field wide">Tên việc
          <input name="title" required maxLength={500} defaultValue={title} placeholder="Ví dụ: Nhắc khách sắp hết mực tuần này" />
        </label>
        <div className="field-grid">
          {spec.fields.map((f) => <Field key={f.name} f={f} value={values[f.name]} formats={formats} />)}
        </div>
        <div className="form-foot">
          <button type="submit">Giao và chạy ngay</button>
          <span className="muted">Chi phí ước tính {spec.cost}. Ô để trống dùng mặc định.</span>
        </div>
      </form>
    </section>
  );
}

function Field({ f, value, formats }) {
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
