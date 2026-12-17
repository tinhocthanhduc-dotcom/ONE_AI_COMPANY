import Link from "next/link";
import { Nav } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { int, vnd } from "../lib/revenue.mjs";
import { qty } from "../lib/stock.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

const PARTS = { fixed: "Phí cố định", service: "Phí dịch vụ", payment: "Phí thanh toán / xử lý giao dịch",
  commission: "Hoa hồng sàn", affiliate: "Hoa hồng tiếp thị liên kết", shipping: "Phí vận chuyển shop trả", other: "Phí khác" };

function month(raw) {
  return typeof raw === "string" && /^\d{4}-(0[1-9]|1[0-2])$/.test(raw) ? raw : "";
}

function shift(m, n) {
  const [y, mo] = m.split("-").map(Number);
  const i = y * 12 + mo - 1 + n;
  return `${Math.floor(i / 12)}-${String((i % 12) + 1).padStart(2, "0")}`;
}

function pct(v) {
  return typeof v === "number" ? `${v.toLocaleString("vi-VN")}%` : "—";
}

// ONE-171: profit after marketplace fees and cost of goods, computed by the API (profit.py) for one month.
export default async function Profit({ searchParams }) {
  const { month: raw } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const nav = <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />;
  if (role !== "admin" && role !== "owner") {
    return <main>{nav}<h1>Lãi thật</h1><p role="alert">Chỉ admin và chủ xem được lãi.</p></main>;
  }
  const m = month(raw);
  const data = await load(`/org/profit${m ? `?month=${m}` : ""}`);
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const t = body?.total || {};
  const shown = month(body?.month) || m;
  const parts = Object.entries(body?.fee_parts || {}).filter(([, v]) => Number(v) > 0);
  return (
    <main>
      {nav}
      <PageHead title="Lãi thật" intro="Lãi = doanh thu − phí sàn − giá vốn hàng bán. Đơn hủy, trả không tính. Phí lấy theo file Doanh thu của sàn nếu đã tải, chưa có thì lấy phí ước tính ghi trên file đơn (Shopee)." />
      {shown ? (
        <nav aria-label="Tháng" className="chips filter">
          <Link className="chip" href={`/profit?month=${shift(shown, -1)}`}>← Tháng trước</Link>
          <span className="chip" aria-current="true">Tháng {shown.slice(5)}/{shown.slice(0, 4)}</span>
          <Link className="chip" href={`/profit?month=${shift(shown, 1)}`}>Tháng sau →</Link>
        </nav>
      ) : null}
      <LoadError status={data.status} />
      {body ? (
        <>
          <div className="facts">
            <div className="fact"><span className="fact-label">Doanh thu</span><span className="fact-value">{vnd(t.revenue_minor)}</span><span className="fact-note">{int(t.orders)} đơn</span></div>
            <div className="fact"><span className="fact-label">Phí sàn</span><span className="fact-value">{vnd(t.fee_minor)}</span><span className="fact-note">{t.revenue_minor ? pct(Math.round((1000 * t.fee_minor) / t.revenue_minor) / 10) : "—"} doanh thu</span></div>
            <div className="fact"><span className="fact-label">Giá vốn</span><span className="fact-value">{vnd(t.cogs_minor)}</span><span className="fact-note">{qty(t.units)} sản phẩm</span></div>
            <div className="fact"><span className="fact-label">Lãi thật</span><span className="fact-value">{vnd(t.profit_minor)}</span><span className="fact-note">Biên lãi {pct(t.margin_percent)}</span></div>
          </div>
          {int(t.orders_without_fees) > 0 ? <p className="hint">{int(t.orders_without_fees)} đơn chưa có số phí (thường là đơn TikTok Shop): tải file Bảng sao kê / Doanh thu của sàn ở Nguồn dữ liệu để trừ phí đúng.</p> : null}
          {Number(t.units_without_cost) > 0 ? <p className="hint">{qty(t.units_without_cost)} sản phẩm bán chưa có giá vốn ({vnd(t.revenue_without_cost_minor)} doanh thu) nên lãi đang cao hơn thực tế. Ghi giá vốn ở <Link href="/stock">Kho hàng</Link> (kiểm kho hoặc nhập hàng có giá).</p> : null}
          {int(t.orders_estimated) > 0 ? <p><small>{int(t.orders_estimated)} đơn dùng phí ước tính trên file đơn; {int(t.orders_settled)} đơn dùng số sàn đã thanh toán.</small></p> : null}
          <Panel title="Phí sàn theo loại">
            {parts.length === 0 ? <p className="empty">Chưa có số phí nào trong tháng.</p> : (
              <table>
                <thead><tr><th scope="col">Loại phí</th><th scope="col">Số tiền</th></tr></thead>
                <tbody>{parts.map(([k, v]) => <tr key={k}><td>{PARTS[k] || PARTS.other}</td><td>{vnd(v)}</td></tr>)}</tbody>
              </table>
            )}
          </Panel>
          <Panel title="Theo kênh">
            {(body.channels || []).length === 0 ? <p className="empty">Chưa có đơn trong tháng.</p> : (
              <table>
                <thead><tr><th scope="col">Kênh</th><th scope="col">Đơn</th><th scope="col">Doanh thu</th><th scope="col">Phí sàn</th><th scope="col">Giá vốn</th><th scope="col">Lãi</th><th scope="col">Biên lãi</th></tr></thead>
                <tbody>{body.channels.map((c) => (
                  <tr key={text(c.channel)}><td>{text(c.channel)}</td><td>{int(c.orders)}</td><td>{vnd(c.revenue_minor)}</td><td>{vnd(c.fee_minor)}{int(c.orders_without_fees) > 0 ? <small> · {int(c.orders_without_fees)} đơn chưa có phí</small> : null}</td><td>{vnd(c.cogs_minor)}</td><td>{vnd(c.profit_minor)}</td><td>{pct(c.margin_percent)}</td></tr>
                ))}</tbody>
              </table>
            )}
          </Panel>
          <Panel title="Theo sản phẩm">
            {(body.products || []).length === 0 ? <p className="empty">Chưa có sản phẩm bán trong tháng.</p> : (
              <table>
                <thead><tr><th scope="col">SKU</th><th scope="col">Tên</th><th scope="col">Đã bán</th><th scope="col">Doanh thu</th><th scope="col">Phí sàn</th><th scope="col">Giá vốn</th><th scope="col">Lãi</th><th scope="col">Biên lãi</th></tr></thead>
                <tbody>{body.products.map((p) => (
                  <tr key={text(p.key)}><td>{text(p.key)}</td><td>{text(p.name) || "—"}</td><td>{qty(p.units)}</td><td>{vnd(p.revenue_minor)}</td><td>{vnd(p.fee_minor)}</td><td>{Number(p.units_without_cost) > 0 ? <span className="badge state-warn">Chưa có giá vốn</span> : vnd(p.cogs_minor)}</td><td>{vnd(p.profit_minor)}</td><td>{pct(p.margin_percent)}</td></tr>
                ))}</tbody>
              </table>
            )}
            {int(body.products_total) > (body.products || []).length ? <p><small>Hiện {(body.products || []).length} sản phẩm doanh thu cao nhất trên {int(body.products_total)}.</small></p> : null}
            <p><small>Phí của một đơn chia cho từng sản phẩm theo tỷ lệ doanh thu trong đơn.</small></p>
          </Panel>
        </>
      ) : null}
    </main>
  );
}
