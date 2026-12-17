import { Nav, Notice } from "../lib/messages.js";
import { PageHead, Panel } from "../lib/PageParts.js";
import { AGENT_ROLES, ROLE_LABELS } from "../lib/forms.mjs";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

export default async function Agents({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const agents = await load("/org/agents");
  const catalog = await load("/org/model-catalog");
  const models = catalog.status === 200 && Array.isArray(catalog.body) ? catalog.body : [];
  const label = (key) => text(models.find((m) => m.key === key)?.label || key || "fake");
  const rows = agents.status === 200 && Array.isArray(agents.body) ? agents.body : [];
  const admin = ["admin", "owner"].includes(me.body?.role);
  const owner = me.body?.role === "owner";
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Đội agent" intro="Các agent phòng ban của công ty, model đang dùng và trạng thái." />
      <Notice ok={ok} error={error} />
      {agents.status !== 200 ? <p role="alert">Không tải được agent (mã {agents.status}).</p> : null}
      {rows.length ? (
        <Panel title={`${rows.length} agent · ${rows.filter((a) => a.status === "active").length} đang hoạt động`}>
          <ul className="rows agent-rows">
            {rows.map((a) => {
              const active = a.status === "active";
              return (
                <li key={text(a.id)} className="row agent-row">
                  <div className="row-text">
                    <strong>{ROLE_LABELS[a.role_key] || text(a.role_key)}</strong>
                    <span className="row-meta">Mã {text(a.id).slice(0, 8)} · {label(a.model_key)}</span>
                  </div>
                  <span className={active ? "badge state-ok" : "badge"}>{active ? "Đang hoạt động" : "Tạm dừng"}</span>
                  {/* ONE-141: the row stays quiet: "Bật lại" shows only for a paused agent; model and pause sit under "Thay đổi". */}
                  <div className="agent-actions">
                    {admin && !active ? statusForm(a, active) : null}
                    {(owner && models.length) || (admin && active) ? (
                      <details className="agent-edit">
                        <summary className="btn btn-quiet">Thay đổi</summary>
                        <div className="agent-edit-body">
                          {owner && models.length ? (
                            <form method="post" action="/actions/agent-model" className="agent-model">
                              <input type="hidden" name="agent_id" value={text(a.id)} />
                              <select name="model_key" defaultValue={text(a.model_key || "fake")} aria-label={`Model của ${ROLE_LABELS[a.role_key] || text(a.role_key)}`}>
                                {models.map((m) => <option key={text(m.key)} value={text(m.key)}>{text(m.label)}</option>)}
                              </select>
                              <button type="submit" className="btn btn-quiet">Đổi model</button>
                            </form>
                          ) : null}
                          {admin && active ? statusForm(a, active) : null}
                        </div>
                      </details>
                    ) : null}
                  </div>
                </li>
              );
            })}
          </ul>
        </Panel>
      ) : null}
      {owner ? (
        <p className="note">
          Model thật chỉ chạy khi máy chủ bật ONE_REAL_MODELS=1 và có khóa API; nếu chưa bật, task của agent dùng model thật sẽ
          báo lỗi và không tốn tiền. Mỗi lần gọi trừ ngân sách tháng theo giá trong danh mục (đồng / 1 triệu token):{" "}
          {models.filter((m) => m.key !== "fake").map((m) => `${text(m.label)} vào ${Number(m.input_vnd_per_mtok).toLocaleString("vi-VN")}, ra ${Number(m.output_vnd_per_mtok).toLocaleString("vi-VN")}`).join("; ")}.
        </p>
      ) : null}
      {admin ? (
        <Panel title="Thêm agent">
          <form method="post" action="/actions/agent-create" className="inline filter-form">
            <label>Phòng <select name="role_key">{AGENT_ROLES.map((r) => <option key={r} value={r}>{ROLE_LABELS[r]}</option>)}</select></label>
            <button type="submit" className="btn">Tạo agent</button>
          </form>
        </Panel>
      ) : null}
    </main>
  );
}

// Pause / resume one agent (admin+). Resume is the main button; pause is quiet, inside "Thay đổi".
function statusForm(a, active) {
  return (
    <form method="post" action="/actions/agent-status">
      <input type="hidden" name="agent_id" value={text(a.id)} />
      <input type="hidden" name="status" value={active ? "suspended" : "active"} />
      <button type="submit" className={active ? "btn btn-quiet" : "btn"}>{active ? "Tạm dừng agent" : "Bật lại"}</button>
    </form>
  );
}
