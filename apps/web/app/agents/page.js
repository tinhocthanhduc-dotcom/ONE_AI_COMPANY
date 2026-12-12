import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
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
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <PageHead title="Đội agent" intro="Các agent phòng ban của công ty, model đang dùng và trạng thái." />
      <Notice ok={ok} error={error} />
      {agents.status !== 200 ? <p role="alert">Không tải được agent (mã {agents.status}).</p> : null}
      <ul>
        {rows.map((a) => (
          <li key={text(a.id)}>
            {ROLE_LABELS[a.role_key] || text(a.role_key)} · {text(a.id).slice(0, 8)} · {a.status === "active" ? "đang hoạt động" : "tạm dừng"} · model: {label(a.model_key)}
            {admin ? (
              <form method="post" action="/actions/agent-status" style={{ display: "inline", marginLeft: "1em" }}>
                <input type="hidden" name="agent_id" value={text(a.id)} />
                <input type="hidden" name="status" value={a.status === "active" ? "suspended" : "active"} />
                <button type="submit">{a.status === "active" ? "Tạm dừng" : "Bật lại"}</button>
              </form>
            ) : null}
            {owner && models.length ? (
              <form method="post" action="/actions/agent-model" style={{ display: "inline", marginLeft: "1em" }}>
                <input type="hidden" name="agent_id" value={text(a.id)} />
                <select name="model_key" defaultValue={text(a.model_key || "fake")} aria-label="Chọn model">
                  {models.map((m) => <option key={text(m.key)} value={text(m.key)}>{text(m.label)}</option>)}
                </select>{" "}
                <button type="submit">Đổi model</button>
              </form>
            ) : null}
          </li>
        ))}
      </ul>
      {owner ? (
        <p>
          Model thật chỉ chạy khi máy chủ bật ONE_REAL_MODELS=1 và có khóa API; nếu chưa bật, task của agent dùng model thật sẽ
          báo lỗi và không tốn tiền. Mỗi lần gọi trừ ngân sách tháng theo giá trong danh mục (đồng / 1 triệu token):{" "}
          {models.filter((m) => m.key !== "fake").map((m) => `${text(m.label)} vào ${Number(m.input_vnd_per_mtok).toLocaleString("vi-VN")}, ra ${Number(m.output_vnd_per_mtok).toLocaleString("vi-VN")}`).join("; ")}.
        </p>
      ) : null}
      {admin ? (
        <form method="post" action="/actions/agent-create">
          <label>Thêm agent <select name="role_key">{AGENT_ROLES.map((r) => <option key={r} value={r}>{ROLE_LABELS[r]}</option>)}</select></label>{" "}
          <button type="submit">Tạo</button>
        </form>
      ) : null}
    </main>
  );
}
