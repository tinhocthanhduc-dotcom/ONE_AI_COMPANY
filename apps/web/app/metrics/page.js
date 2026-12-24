import { Nav } from "../lib/messages.js";
import { PageHead, Panel } from "../lib/PageParts.js";
import { monthRange, vnMonthStart } from "../lib/forms.mjs";
import { formatVnd, number, text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

const fmt = (v) => new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 3 }).format(number(v) ?? 0);
const list = (v) => (Array.isArray(v) ? v.slice(0, 10) : []);
const ENTITY = { products: "Sản phẩm", customers: "Khách hàng", orders: "Đơn hàng", order_lines: "Dòng đơn", inventory: "Tồn kho", receivables: "Công nợ", receipts: "Báo thu", service_tickets: "Phiếu dịch vụ", ink_calls: "Cuộc gọi mực", contracts: "Hợp đồng mực", equipment: "Máy tại khách", pl_months: "Lãi lỗ tháng (app)" };

function Row({ label, children, alert }) {
  return <tr><th scope="row">{label}</th><td>{alert ? <strong role="alert">{children}</strong> : children}</td></tr>;
}

export default async function Metrics({ searchParams }) {
  const { month } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  if (role !== "admin" && role !== "owner") {
    return (<main><Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} /><h1>Số liệu bán hàng</h1><p role="alert">Chỉ admin và owner xem được số liệu kinh doanh.</p></main>);
  }
  const range = monthRange(month) || monthRange(vnMonthStart().slice(0, 7));
  const r = await load(`/org/business-metrics?from=${range.from}&to=${range.to}`);
  const m = r.status === 200 && r.body && typeof r.body === "object" ? r.body : null;
  const s = m?.sales || {};
  const inv = m?.inventory || {};
  const rec = m?.receivables || {};
  const cash = m?.cash_in || {};
  const svc = m?.service || {};
  const data = m?.data || {};
  const entities = data.entities && typeof data.entities === "object" ? Object.entries(data.entities).slice(0, 10) : [];
  return (
    <main>
      <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Số liệu bán hàng" intro="Bán hàng, tồn kho, công nợ, tiền về, phiếu dịch vụ do hệ thống tính từ dữ liệu đã đồng bộ ở trang Nguồn dữ liệu, không qua AI.">
        <form method="get" action="/metrics" className="inline filter-form">
          <label>Tháng <input type="month" name="month" defaultValue={range.month} /></label> <button type="submit" className="btn btn-quiet">Xem</button>
        </form>
      </PageHead>
      {m === null ? <p role="alert">Không tải được số liệu (mã {r.status}).</p> : (
        <>
          {number(data.sources_key_rejected) ? (
            <p role="alert">Khóa kết nối bị từ chối ở {fmt(data.sources_key_rejected)} nguồn: số dưới đây dừng ở lần đồng bộ cuối. Đổi khóa ở trang <a href="/sources">Nguồn dữ liệu</a>.</p>
          ) : null}
          {number(data.sources_failed) || number(data.sources_stale_other) ? (
            <p role="alert">Có {fmt(data.sources_failed)} nguồn lỗi và {fmt(data.sources_stale_other)} nguồn chậm đồng bộ: số dưới đây có thể chưa mới.</p>
          ) : null}

          <Panel title={`Bán hàng tháng ${range.month}`}>
          <table><tbody>
            <Row label="Doanh thu">{formatVnd(s.revenue_minor)}</Row>
            <Row label="Số đơn">{fmt(s.orders)} (giá trị trung bình {formatVnd(s.average_order_minor)})</Row>
            <Row label="Giảm giá">{formatVnd(s.discount_minor)}</Row>
            <Row label="Đơn hủy / trả">{fmt(s.cancelled_orders)}</Row>
            <Row label="Số khách mua">{fmt(s.customers)}</Row>
            <Row label="Lãi gộp">{formatVnd(s.gross_profit_minor)} (tính trên {fmt(s.cost_coverage_percent)}% doanh thu có giá vốn)</Row>
          </tbody></table>

          <h3>Sản phẩm bán chạy</h3>
          {list(m.top_products).length === 0 ? <p>Chưa có dòng đơn trong tháng.</p> : (
            <table>
              <thead><tr><th>Sản phẩm</th><th>Doanh thu</th><th>Số lượng</th></tr></thead>
              <tbody>{list(m.top_products).map((p) => (
                <tr key={text(p.key)}><td>{p.key === "unmatched" ? "Chưa khớp sản phẩm" : text(p.label)}</td><td>{formatVnd(p.revenue_minor)}</td><td>{fmt(p.units)}</td></tr>
              ))}</tbody>
            </table>
          )}

          <h3>Theo kênh bán</h3>
          {list(m.top_channels).length === 0 ? <p>Chưa có đơn trong tháng.</p> : (
            <table>
              <thead><tr><th>Kênh</th><th>Doanh thu</th><th>Số đơn</th></tr></thead>
              <tbody>{list(m.top_channels).map((c, i) => (
                <tr key={i}><td>{c.label === null ? "Không ghi kênh" : text(c.label)}</td><td>{formatVnd(c.revenue_minor)}</td><td>{fmt(c.orders)}</td></tr>
              ))}</tbody>
            </table>
          )}

          </Panel>
          <Panel title="Tồn kho hiện tại">
          <table><tbody>
            <Row label="Mặt hàng (theo kho)">{fmt(inv.items)} ở {fmt(inv.warehouses)} kho</Row>
            <Row label="Hết hàng">{fmt(inv.out_of_stock)}</Row>
            <Row label="Âm kho" alert={number(inv.negative) > 0}>{fmt(inv.negative)}</Row>
            <Row label="Giá trị theo giá vốn">{formatVnd(inv.value_at_cost_minor)} ({fmt(inv.costed_items)} mặt hàng có giá vốn)</Row>
            <Row label="Chưa khớp sản phẩm">{fmt(inv.unmatched)}</Row>
            <Row label="Bản chụp cũ nhất">{fmt(inv.oldest_snapshot_days)} ngày trước</Row>
          </tbody></table>

          </Panel>
          <Panel title="Công nợ phải thu hiện tại">
          <table><tbody>
            <Row label="Còn phải thu">{formatVnd(rec.open_minor)} ({fmt(rec.open_items)} khoản, {fmt(rec.customers_open)} khách)</Row>
            <Row label="Quá hạn" alert={number(rec.overdue_minor) > 0}>{formatVnd(rec.overdue_minor)} ({fmt(rec.overdue_items)} khoản)</Row>
            <Row label="Quá hạn 1–30 ngày">{formatVnd(rec.overdue_1_30_minor)}</Row>
            <Row label="Quá hạn 31–60 ngày">{formatVnd(rec.overdue_31_60_minor)}</Row>
            <Row label="Quá hạn 61–90 ngày">{formatVnd(rec.overdue_61_90_minor)}</Row>
            <Row label="Quá hạn trên 90 ngày">{formatVnd(rec.overdue_over_90_minor)}</Row>
            <Row label="Một khách nợ nhiều nhất">{formatVnd(rec.largest_customer_open_minor)}</Row>
            <Row label="Không có hạn">{fmt(rec.no_due_date_items)} khoản</Row>
            <Row label="Thu vượt số phải thu" alert={number(rec.overpaid_items) > 0}>{fmt(rec.overpaid_items)} khoản</Row>
          </tbody></table>

          </Panel>
          <Panel title={`Tiền về và phiếu dịch vụ tháng ${range.month}`}>
          <table><tbody>
            <Row label="Tiền về (Báo thu đã xác nhận)">{formatVnd(cash.received_minor)} ({fmt(cash.receipts)} phiếu thu)</Row>
            <Row label="Thu đơn bán">{formatVnd(cash.order_minor)}</Row>
            <Row label="Thu phiếu dịch vụ">{formatVnd(cash.service_ticket_minor)}</Row>
            <Row label="Thu nợ đầu kỳ">{formatVnd(cash.opening_debt_minor)}</Row>
            <Row label="Báo thu chờ xác nhận (hiện tại)" alert={number(cash.pending_items) > 0}>{formatVnd(cash.pending_minor)} ({fmt(cash.pending_items)} phiếu)</Row>
            <Row label="Phiếu dịch vụ mở trong tháng">{fmt(svc.opened)} (hỏng/hủy {fmt(svc.failed_or_cancelled)})</Row>
            <Row label="Phiếu dịch vụ xong trong tháng">{fmt(svc.completed)} ({formatVnd(svc.completed_total_minor)})</Row>
            <Row label="Phiếu đang mở (hiện tại)" alert={number(svc.open_over_7_days) > 0}>{fmt(svc.open_now)}, mở quá 7 ngày {fmt(svc.open_over_7_days)}</Row>
          </tbody></table>

          </Panel>
          <Panel title="Độ mới dữ liệu">
          {entities.length === 0 ? <p className="empty">Chưa có nguồn dữ liệu. Owner thêm ở trang Nguồn dữ liệu.</p> : (
            <table>
              <thead><tr><th>Loại dữ liệu</th><th>Đang chạy</th><th>Lỗi</th><th>Chờ xác minh</th><th>Chậm đồng bộ</th><th>Đồng bộ gần nhất</th></tr></thead>
              <tbody>{entities.map(([key, e]) => (
                <tr key={text(key)}>
                  <td>{ENTITY[key] || text(key)}</td><td>{fmt(e?.active)}</td><td>{fmt(e?.failed)}</td><td>{fmt(e?.pending)}</td><td>{fmt(e?.stale)}</td>
                  <td>{number(e?.hours_since_sync) === null ? "chưa có" : `${fmt(e.hours_since_sync)} giờ trước`}</td>
                </tr>
              ))}</tbody>
            </table>
          )}
          </Panel>
          <p><small>Doanh thu là tổng tiền các đơn không hủy trong tháng (giờ {text(m.timezone)}). Lãi gộp chỉ tính các dòng có giá vốn. Tên khách hàng không hiển thị ở đây.</small></p>
        </>
      )}
    </main>
  );
}
