import { formatVnd, text } from "../lib/report.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { ROLE_LABELS, vnMonthStart } from "../lib/forms.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

export default async function Setup({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const policy = await load("/org/policy-versions/current");
  const agents = await load("/org/agents");
  const budgets = await load("/org/budgets");
  const agentRows = agents.status === 200 && Array.isArray(agents.body) ? agents.body : [];
  const budgetRows = budgets.status === 200 && Array.isArray(budgets.body) ? budgets.body : [];
  const orgId = text(me.body?.organization_id);
  const label = (row) => (row?.scope === "org" ? "Tổ chức" : `Agent ${ROLE_LABELS[agentRows.find((a) => a.id === row?.scope_id)?.role_key] || ""} ${text(row?.scope_id).slice(0, 8)}`);
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Chính sách & ngân sách" intro="Chính sách và ngân sách tháng của công ty: agent chỉ chạy khi có cả hai. Chỉ owner thao tác được." />
      <Notice ok={ok} error={error} />
      <p><small>Ngân sách cần có cho cả tổ chức lẫn từng agent.</small></p>

      <section>
        <h2>1. Chính sách</h2>
        {policy.status === 200 ? <p>Đã có chính sách phiên bản {text(policy.body?.version)}.</p> : (
          <form method="post" action="/actions/policy-create"><button type="submit">Tạo chính sách mặc định</button></form>
        )}
      </section>

      <section>
        <h2>2. Ngân sách tháng {vnMonthStart().slice(0, 7)} (giờ Việt Nam)</h2>
        {budgets.status !== 200 ? <p role="alert">Không tải được ngân sách (mã {budgets.status}).</p> : null}
        <ul>
          {budgetRows.map((b) => (
            <li key={text(b.id)}>{label(b)} · {text(b.period)} từ {text(b.period_start)} · hạn mức {formatVnd(b.limit_minor)} · đã dùng {formatVnd(b.spent_minor)} · đang giữ {formatVnd(b.reserved_minor)}</li>
          ))}
        </ul>
        <form method="post" action="/actions/budget-create">
          <input type="hidden" name="scope" value="org" />
          <input type="hidden" name="scope_id" value={orgId} />
          <label>Ngân sách tổ chức (đồng) <input name="limit" inputMode="numeric" pattern="[0-9]+" required /></label> <button type="submit">Tạo</button>
        </form>
        <form method="post" action="/actions/budget-create">
          <input type="hidden" name="scope" value="agent" />
          <label>Agent <select name="scope_id" required>
            {agentRows.map((a) => <option key={a.id} value={text(a.id)}>{ROLE_LABELS[a.role_key] || text(a.role_key)} · {text(a.id).slice(0, 8)}</option>)}
          </select></label>{" "}
          <label>Ngân sách (đồng) <input name="limit" inputMode="numeric" pattern="[0-9]+" required /></label> <button type="submit">Tạo</button>
        </form>
        <p><small>Agent dùng model giả thì chi phí là số giả lập; agent đã chọn model thật (trang Agent) thì trừ tiền thật. Xem và sửa mức ngân sách ở trang <a href="/costs">Chi phí</a>.</small></p>
      </section>
    </main>
  );
}
