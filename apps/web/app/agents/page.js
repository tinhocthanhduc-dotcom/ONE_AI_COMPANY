import { Nav, Notice } from "../lib/messages.js";
import { AGENT_ROLES, ROLE_LABELS } from "../lib/forms.mjs";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

export default async function Agents({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const agents = await load("/org/agents");
  const rows = agents.status === 200 && Array.isArray(agents.body) ? agents.body : [];
  const admin = ["admin", "owner"].includes(me.body?.role);
  return (
    <main>
      <Nav role={me.body?.role} />
      <h1>Agent</h1>
      <Notice ok={ok} error={error} />
      {agents.status !== 200 ? <p role="alert">Không tải được agent (mã {agents.status}).</p> : null}
      <ul>
        {rows.map((a) => (
          <li key={text(a.id)}>
            {ROLE_LABELS[a.role_key] || text(a.role_key)} · {text(a.id).slice(0, 8)} · {a.status === "active" ? "đang hoạt động" : "tạm dừng"}
            {admin ? (
              <form method="post" action="/actions/agent-status" style={{ display: "inline", marginLeft: "1em" }}>
                <input type="hidden" name="agent_id" value={text(a.id)} />
                <input type="hidden" name="status" value={a.status === "active" ? "suspended" : "active"} />
                <button type="submit">{a.status === "active" ? "Tạm dừng" : "Bật lại"}</button>
              </form>
            ) : null}
          </li>
        ))}
      </ul>
      {admin ? (
        <form method="post" action="/actions/agent-create">
          <label>Thêm agent <select name="role_key">{AGENT_ROLES.map((r) => <option key={r} value={r}>{ROLE_LABELS[r]}</option>)}</select></label>{" "}
          <button type="submit">Tạo</button>
        </form>
      ) : null}
    </main>
  );
}
