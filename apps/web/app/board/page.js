import { CHECK_LABELS, FLAG_LABELS, change, count, weekParam } from "../lib/board.mjs";
import { Nav } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { formatVnd, text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-056: one page of the last seven days, computed and cross-checked by code (no model).
export default async function Board({ searchParams }) {
  const { week_end: raw } = await searchParams;
  const week = weekParam(raw);
  const me = await load("/me");
  const data = week === null ? { status: 422 } : await load(week ? `/org/board/weekly?week_end=${week}` : "/org/board/weekly");
  const b = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const s = b?.sales?.this_week || {};
  const p = b?.sales?.previous_week || {};
  const ci = b?.cash_in?.this_week || {};
  const cp = b?.cash_in?.previous_week || {};
  const sv = b?.service?.this_week || {};
  const sp = b?.service?.previous_week || {};
  const flags = Array.isArray(b?.flags) ? b.flags.slice(0, 20) : [];
  const actions = Array.isArray(b?.next_actions) ? b.next_actions.slice(0, 3) : [];
  const checks = Array.isArray(b?.checks) ? b.checks.slice(0, 10) : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Bảng tuần" intro="Một trang tóm tắt 7 ngày qua: doanh thu, công nợ, kho, chi phí AI và việc cần làm." />
      <form method="get" action="/board">
        <label>Tuần kết thúc ngày (trống = hôm qua) <input type="date" name="week_end" defaultValue={week || ""} /></label>{" "}
        <button type="submit">Xem</button>
      </form>
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này (có số bán hàng và tin khách).</p> : null}
      {data.status === 422 ? <p role="alert">Ngày không hợp lệ (phải là ngày đã qua, trong 400 ngày).</p> : null}
      {data.status !== 200 && data.status !== 403 && data.status !== 422 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {b ? (
        <>
          <p>Tuần {text(b.week?.from)} → {text(b.week?.to)} (so với {text(b.week?.previous_from)} → {text(b.week?.previous_to)}). Mọi số do hệ thống tính, không qua AI.</p>
          <section>
            <h2>3 việc nên làm</h2>
            {actions.length ? <ol>{actions.map((a, i) => <li key={i}>{text(a)}</li>)}</ol> : <p>Không có cờ nào tuần này.</p>}
          </section>
          <section>
            <h2>Bán hàng</h2>
            <table>
              <thead><tr><th></th><th>Tuần này</th><th>Tuần trước</th><th>Thay đổi</th></tr></thead>
              <tbody>
                <tr><td>Doanh thu</td><td>{formatVnd(s.revenue_minor)}</td><td>{formatVnd(p.revenue_minor)}</td><td>{change(b.sales?.change_percent?.revenue)}</td></tr>
                <tr><td>Số đơn</td><td>{count(s.orders)}</td><td>{count(p.orders)}</td><td>{change(b.sales?.change_percent?.orders)}</td></tr>
                <tr><td>Giá trị đơn trung bình</td><td>{formatVnd(s.average_order_minor)}</td><td>{formatVnd(p.average_order_minor)}</td><td></td></tr>
                <tr><td>Lãi gộp (phần có giá vốn)</td><td>{formatVnd(s.gross_profit_minor)}</td><td>{formatVnd(p.gross_profit_minor)}</td><td></td></tr>
                <tr><td>Đơn hủy</td><td>{count(s.cancelled_orders)}</td><td>{count(p.cancelled_orders)}</td><td></td></tr>
              </tbody>
            </table>
          </section>
          <section>
            <h2>Tiền về và phiếu dịch vụ</h2>
            <table>
              <thead><tr><th></th><th>Tuần này</th><th>Tuần trước</th><th>Thay đổi</th></tr></thead>
              <tbody>
                <tr><td>Tiền về (Báo thu đã xác nhận)</td><td>{formatVnd(ci.received_minor)}</td><td>{formatVnd(cp.received_minor)}</td><td>{change(b.cash_in?.change_percent)}</td></tr>
                <tr><td>· thu đơn bán</td><td>{formatVnd(ci.order_minor)}</td><td>{formatVnd(cp.order_minor)}</td><td></td></tr>
                <tr><td>· thu phiếu dịch vụ</td><td>{formatVnd(ci.service_ticket_minor)}</td><td>{formatVnd(cp.service_ticket_minor)}</td><td></td></tr>
                <tr><td>· thu nợ đầu kỳ</td><td>{formatVnd(ci.opening_debt_minor)}</td><td>{formatVnd(cp.opening_debt_minor)}</td><td></td></tr>
                <tr><td>Phiếu dịch vụ mở</td><td>{count(sv.opened)}</td><td>{count(sp.opened)}</td><td></td></tr>
                <tr><td>Phiếu dịch vụ xong</td><td>{count(sv.completed)} ({formatVnd(sv.completed_total_minor)})</td><td>{count(sp.completed)} ({formatVnd(sp.completed_total_minor)})</td><td></td></tr>
              </tbody>
            </table>
            <p>Báo thu chờ xác nhận: {count(ci.pending_items)} ({formatVnd(ci.pending_minor)}). Phiếu đang mở: {count(sv.open_now)}, mở quá 7 ngày {count(sv.open_over_7_days)}.</p>
          </section>
          <section>
            <h2>Các phòng ban</h2>
            <ul>
              <li>Công nợ: đang mở {formatVnd(b.receivables?.open_minor)}, quá hạn {formatVnd(b.receivables?.overdue_minor)} ({count(b.receivables?.overdue_items)} khoản)</li>
              <li>Kho: {count(b.inventory?.items)} dòng tồn, hết/âm {count(b.inventory?.out_of_stock)}</li>
              <li>CSKH: đang chờ {count(b.support?.open)} (quá hạn {count(b.support?.overdue)}, khiếu nại quá hạn {count(b.support?.overdue_complaints)})</li>
              <li>Đánh giá Google 90 ngày: {count(b.reviews?.total)}, chưa trả lời {count(b.reviews?.unanswered)} (từ 3 sao trở xuống {count(b.reviews?.unanswered_low)})</li>
              <li>Gửi ra ngoài trong tuần: đã gửi {count(b.outbound?.sent)}, lỗi {count(b.outbound?.failed)}, chưa rõ {count(b.outbound?.needs_reconciliation)}</li>
              <li>Chờ duyệt: {count(b.approvals?.pending)} (hết hạn {count(b.approvals?.pending_expired)})</li>
              <li>Agent: {count(b.agents?.done)} lượt xong, {count(b.agents?.failed)} lượt lỗi</li>
              <li>Chi phí AI trong tuần: {formatVnd(b.costs?.actual_minor)} ({count(b.costs?.calls)} lần gọi){Number.isInteger(b.costs?.month_used_percent) ? ` · ngân sách tháng đã dùng ${b.costs.month_used_percent}%` : ""}</li>
              <li>Nguồn dữ liệu: lỗi {count(b.data?.sources_failed)}, lâu chưa đồng bộ {count(b.data?.sources_stale)}{b.data?.sources_key_rejected ? `, bị từ chối khóa ${count(b.data.sources_key_rejected)}` : ""}{b.data?.has_sources ? "" : " (chưa có nguồn nào)"}</li>
              <li>Auditor: {b.audit ? `báo cáo ${text(b.audit.created_at).slice(0, 10)}, cờ: ${(Array.isArray(b.audit.flags) ? b.audit.flags : []).map(text).join(", ") || "không có"}` : "chưa có báo cáo Auditor trong 8 ngày (đặt lịch agent Auditor hằng tuần)"}</li>
            </ul>
          </section>
          <section>
            <h2>Cờ</h2>
            {flags.length ? <ul>{flags.map((f) => <li key={text(f?.key)}>{FLAG_LABELS[f?.key] || text(f?.key)}</li>)}</ul> : <p>Không có.</p>}
          </section>
          <section>
            <h2>Kiểm số (Auditor)</h2>
            <ul>{checks.map((c) => <li key={text(c?.key)}>{c?.ok ? "✓" : "✗"} {CHECK_LABELS[c?.key] || text(c?.key)}{c?.ok ? "" : ` (bảng ${text(String(c?.board))}, nguồn ${text(String(c?.source))})`}</li>)}</ul>
          </section>
        </>
      ) : null}
    </main>
  );
}
