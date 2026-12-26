import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { ROLE_LABELS, monthRange, vnMonthStart } from "../lib/forms.mjs";
import { formatVnd, number, text } from "../lib/report.mjs";
import { planView } from "../lib/plan.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

const STATUS = { ok: "bình thường", warning: "sắp hết (≥ 80%)", exceeded: "đã vượt", overrun: "vượt do usage không rõ — owner cần xử lý" };
const rowsOf = (r) => (r.status === 200 && Array.isArray(r.body?.rows) ? r.body.rows.slice(0, 100) : []);
const fmt = (v) => new Intl.NumberFormat("vi-VN").format(number(v) ?? 0);

function Table({ title, rows, label }) {
  return (
    <>
      <h3>{title}</h3>
      {rows.length === 0 ? <p>Chưa có lần gọi model nào.</p> : (
        <table>
          <thead><tr><th>Mục</th><th>Chi phí</th><th>Đang giữ</th><th>Số lần gọi</th><th>Token vào</th><th>Token ra</th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={text(r.key)}>
                <td>{label(r)}</td><td>{formatVnd(r.actual_minor)}</td><td>{formatVnd(r.open_reserved_minor)}</td>
                <td>{fmt(r.calls)}</td><td>{fmt(r.tokens_in)}</td><td>{fmt(r.tokens_out)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}

export default async function Costs({ searchParams }) {
  const { ok, error, month } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  if (role !== "admin" && role !== "owner") {
    return (<main><Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} /><h1>Chi phí</h1><p role="alert">Chỉ admin và owner xem được chi phí.</p></main>);
  }
  const range = monthRange(month) || monthRange(vnMonthStart().slice(0, 7));
  const q = `from=${range.from}&to=${range.to}`;
  const byDay = await load(`/org/cost-report?${q}&group_by=day`);
  const byAgent = await load(`/org/cost-report?${q}&group_by=agent`);
  const byModel = await load(`/org/cost-report?${q}&group_by=model`);
  const agents = await load("/org/agents");
  const agentRows = agents.status === 200 && Array.isArray(agents.body) ? agents.body : [];
  const plan = planView(await load("/org/plan"));
  const report = byDay.status === 200 ? byDay.body : null;
  const totals = report?.totals || {};
  const budgets = Array.isArray(report?.budgets) ? report.budgets.slice(0, 100) : [];
  const owner = role === "owner";
  const agentName = (id) => {
    const a = agentRows.find((x) => x.id === id);
    return a ? `${ROLE_LABELS[a.role_key] || text(a.role_key)} · ${text(id).slice(0, 8)}` : text(id).slice(0, 8);
  };
  const scopeName = (b) => (b.scope === "org" ? "Tổ chức" : b.scope === "agent" ? `Agent ${agentName(b.scope_id)}` : `Đơn vị ${text(b.scope_id).slice(0, 8)}`);
  return (
    <main>
      <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Chi phí AI" intro="Tiền model AI đã dùng theo agent và ngân sách tháng." />
      <Notice ok={ok} error={error} />
      {byDay.status !== 200 ? <p role="alert">Không tải được báo cáo chi phí (mã {byDay.status}).</p> : null}

      {plan ? (
        <section>
          <h2>Gói {plan.name}</h2>
          <ul>{plan.rows.map((r) => <li key={r.name}>{r.name}: {r.line}{r.full ? " (đã hết)" : ""}</li>)}</ul>
          <p><small>Hết chỗ thì chỉ không thêm được, cái đang có vẫn chạy. Hết lượt thì agent dừng đến đầu tháng sau. Muốn thêm, liên hệ ONE để nâng gói.</small></p>
        </section>
      ) : null}

      <section>
        <h2>Ngân sách kỳ hiện tại (giờ Việt Nam)</h2>
        {budgets.length === 0 ? <p>Chưa có ngân sách cho kỳ này: agent sẽ không chạy. Owner tạo ở Thiết lập › Chính sách &amp; ngân sách.</p> : (
          <table>
            <thead><tr><th>Phạm vi</th><th>Kỳ</th><th>Hạn mức</th><th>Đã dùng</th><th>Đang giữ</th><th>Còn lại</th><th>Trạng thái</th>{owner ? <th>Sửa hạn mức (đồng)</th> : null}</tr></thead>
            <tbody>
              {budgets.map((b) => (
                <tr key={text(b.id)}>
                  <td>{scopeName(b)}</td><td>{b.period === "day" ? "ngày" : "tháng"} {text(b.period_start)}</td>
                  <td>{formatVnd(b.limit_minor)}</td><td>{formatVnd(b.spent_minor)}</td><td>{formatVnd(b.reserved_minor)}</td>
                  <td>{formatVnd(b.remaining_minor)}</td><td>{STATUS[b.status] || text(b.status)}</td>
                  {owner ? (
                    <td>
                      <form method="post" action="/actions/budget-limit">
                        <input type="hidden" name="budget_id" value={text(b.id)} />
                        <input name="limit" inputMode="numeric" pattern="[0-9]+" required defaultValue={text(b.limit_minor)} aria-label="Hạn mức mới" size={12} />{" "}
                        <button type="submit">Lưu</button>
                      </form>
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section>
        <h2>Chi tiêu tháng {range.month}</h2>
        <form method="get" action="/costs">
          <label>Tháng <input type="month" name="month" defaultValue={range.month} /></label> <button type="submit">Xem</button>
        </form>
        <p>
          Tổng: <strong>{formatVnd(totals.actual_minor)}</strong> · đang giữ {formatVnd(totals.open_reserved_minor)} · {fmt(totals.calls)} lần gọi
          {number(totals.unknown_usage_calls) ? <> · <strong role="alert">{fmt(totals.unknown_usage_calls)} lần gọi không rõ usage (task bị chặn, cần kiểm tra)</strong></> : null}
          {number(report?.consistency_issues) ? <> · <strong role="alert">{fmt(report.consistency_issues)} sai lệch sổ ngân sách</strong></> : null}
        </p>
        <Table title="Theo model" rows={rowsOf(byModel)} label={(r) => text(r.key)} />
        <Table title="Theo agent" rows={rowsOf(byAgent)} label={(r) => (r.key === "unassigned" ? "Không gắn agent" : agentName(r.key))} />
        <Table title="Theo ngày" rows={rowsOf(byDay)} label={(r) => text(r.key)} />
        <p><small>Chi phí theo giá danh mục đã duyệt, quy đổi 27.000 đ/USD, làm tròn lên; có thể cao hơn hóa đơn thật của nhà cung cấp một chút.</small></p>
      </section>
    </main>
  );
}
