import { Nav, Notice } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { int, vnd } from "../lib/revenue.mjs";
import { FLAGS, FLAG_CLASS, KINDS, qty } from "../lib/stock.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

const FILTERS = { all: "Tất cả", out: "Hết hàng", low: "Sắp hết", slow: "Bán chậm" };

// ONE-170: the shop's own stock book (shops selling on Shopee / TikTok Shop have no sales software keeping stock).
// Stock on hand, alerts and cost are computed by the API; this page only shows them and posts new moves.
export default async function Stock({ searchParams }) {
  const { ok, error, loc } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const nav = <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />;
  if (role !== "admin" && role !== "owner") {
    return <main>{nav}<h1>Kho hàng</h1><p role="alert">Chỉ admin và chủ xem được kho.</p></main>;
  }
  const filter = typeof loc === "string" && Object.hasOwn(FILTERS, loc) ? loc : "all";
  const data = await load("/org/stock");
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const items = Array.isArray(body?.items) ? body.items.filter((i) => typeof i?.sku === "string") : [];
  const shown = filter === "all" ? items : items.filter((i) => i.flag === filter);
  const s = body?.summary || {};
  const today = typeof body?.as_of === "string" && /^\d{4}-\d{2}-\d{2}$/.test(body.as_of) ? body.as_of : undefined;
  return (
    <main>
      {nav}
      <PageHead title="Kho hàng" intro="Tồn kho theo SKU = lần kiểm kho gần nhất + hàng nhập và điều chỉnh sau đó − hàng đã bán trên đơn (không tính đơn hủy, trả). Đơn sàn tự trừ kho khi tải file đơn ở Nguồn dữ liệu." />
      <Notice ok={ok} error={error} />
      <LoadError status={data.status} />
      {body ? (
        <>
          <div className="facts">
            <div className="fact"><span className="fact-label">Hết hàng</span><span className="fact-value">{int(s.out)}</span><span className="fact-note">SKU còn 0 hoặc âm</span></div>
            <div className="fact"><span className="fact-label">Sắp hết</span><span className="fact-value">{int(s.low)}</span><span className="fact-note">Còn dưới {int(body.low_days)} ngày bán</span></div>
            <div className="fact"><span className="fact-label">Bán chậm</span><span className="fact-value">{int(s.slow)}</span><span className="fact-note">Vốn đọng {vnd(s.slow_value_minor)}</span></div>
            <div className="fact"><span className="fact-label">Giá trị tồn (giá vốn)</span><span className="fact-value">{vnd(s.stock_value_minor)}</span><span className="fact-note">{int(s.uncounted) > 0 ? `${int(s.uncounted)} SKU chưa kiểm kho lần nào` : "Mọi SKU đã có số kiểm kho"}</span></div>
          </div>
          {Number(s.untracked_units_30d) > 0 ? <p className="hint">{qty(s.untracked_units_30d)} sản phẩm bán trong {int(body.window_days)} ngày không có SKU nên không trừ kho được. Điền SKU cho sản phẩm trên sàn rồi tải lại file đơn.</p> : null}
          <nav aria-label="Lọc" className="chips filter">{Object.entries(FILTERS).map(([k, label]) => <a key={k} href={k === "all" ? "/stock" : `/stock?loc=${k}`} className="chip" aria-current={k === filter ? "true" : undefined}>{label}</a>)}</nav>
          <Panel title="Tồn kho theo SKU">
            {shown.length === 0 ? <p className="empty">{items.length === 0 ? "Chưa có hàng nào. Ghi kiểm kho lần đầu ở bên dưới (dán từ Excel: SKU, số lượng, giá vốn)." : "Không có SKU nào trong nhóm này."}</p> : (
              <table>
                <thead><tr><th scope="col">SKU</th><th scope="col">Tên</th><th scope="col">Tồn</th><th scope="col">Bán {int(body.window_days)} ngày</th><th scope="col">Đủ bán</th><th scope="col">Giá vốn</th><th scope="col">Giá trị tồn</th><th scope="col">Tình trạng</th></tr></thead>
                <tbody>
                  {shown.map((i) => (
                    <tr key={i.sku}>
                      <td>{text(i.sku)}</td>
                      <td>{text(i.name) || "—"}</td>
                      <td>{qty(i.on_hand)}</td>
                      <td>{qty(i.sold_30d)}</td>
                      <td>{i.days_left === null || i.days_left === undefined ? "—" : `${int(i.days_left)} ngày`}</td>
                      <td>{i.unit_cost_minor === null ? "—" : vnd(i.unit_cost_minor)}</td>
                      <td>{i.stock_value_minor === null ? "—" : vnd(i.stock_value_minor)}</td>
                      <td><span className={`badge ${FLAG_CLASS[i.flag] || ""}`}>{FLAGS[i.flag] || "—"}</span>{i.counted ? null : <small> · chưa kiểm kho</small>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {body.truncated ? <p><small>Chỉ hiện 2.000 SKU đầu.</small></p> : null}
            <p><small>Sắp hết: còn dưới {int(body.low_days)} ngày theo tốc độ bán {int(body.window_days)} ngày qua. Bán chậm: có hàng từ {int(body.window_days)} ngày trước mà {int(body.window_days)} ngày qua không bán, hoặc tồn đủ bán hơn {int(body.slow_days)} ngày. Giá vốn là bình quân các lần kiểm kho và nhập hàng có ghi giá.</small></p>
          </Panel>
          <Panel title="Ghi kho">
            <form method="post" action="/actions/stock" className="stack">
              <label>Loại <select name="kind" defaultValue="receive">{Object.entries(KINDS).map(([k, label]) => <option key={k} value={k}>{label}</option>)}</select></label>
              <label>Ngày <input type="date" name="moved_on" defaultValue={today} max={today} required /></label>
              <label>Danh sách hàng (dán từ Excel, hoặc gõ mỗi dòng: SKU; số lượng; giá vốn; tên)
                <textarea name="lines" rows={8} required placeholder={"AO-DEN-M; 40; 55000; Áo thun đen M\nAO-TRANG-L; 25; 55000"} />
              </label>
              <label>Ghi chú <input name="note" maxLength={300} placeholder="VD: Nhập lô tháng 12, NCC Minh Anh" /></label>
              <p className="hint">Kiểm kho đặt lại số tồn của SKU vào cuối ngày đã chọn. Nhập hàng cộng thêm và ghi giá vốn. Điều chỉnh: số âm để trừ (hỏng, mất), số dương để cộng; không ghi giá. Đã ghi thì không sửa, nhầm thì ghi điều chỉnh hoặc kiểm kho lại.</p>
              <button type="submit" className="btn">Ghi kho</button>
            </form>
          </Panel>
          {Array.isArray(body.recent) && body.recent.length > 0 ? (
            <Panel title="Lần ghi gần đây">
              <table>
                <thead><tr><th scope="col">Ngày</th><th scope="col">Loại</th><th scope="col">Số dòng</th><th scope="col">Tổng số lượng</th><th scope="col">Ghi chú</th></tr></thead>
                <tbody>
                  {body.recent.map((r) => (
                    <tr key={r.batch_id}><td>{text(r.moved_on)}</td><td>{KINDS[r.kind] || "—"}</td><td>{int(r.lines)}</td><td>{qty(r.quantity)}</td><td>{text(r.note) || "—"}</td></tr>
                  ))}
                </tbody>
              </table>
            </Panel>
          ) : null}
        </>
      ) : null}
    </main>
  );
}
