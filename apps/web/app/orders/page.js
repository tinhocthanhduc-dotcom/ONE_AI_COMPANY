import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { Nav } from "../lib/messages.js";
import { text } from "../lib/report.mjs";
import { int, vnd } from "../lib/revenue.mjs";
import { ORDER_DAYS, customerCode, days as pickDays } from "../lib/salespages.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

function vn(value) {
  if (!value) return "";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh", dateStyle: "short", timeStyle: "short" });
}

// ONE-116: the latest orders synced from the business's own software (ONE never writes orders back).
export default async function Orders({ searchParams }) {
  const { days: rawDays, customer: rawCustomer } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const nav = <Nav role={role} ledger={me.body?.ledger === true} />;
  if (role !== "admin" && role !== "owner") {
    return <main>{nav}<h1>Đơn hàng</h1><p role="alert">Chỉ admin và chủ xem được đơn hàng.</p></main>;
  }
  const d = pickDays(rawDays);
  const code = customerCode(rawCustomer);
  const query = new URLSearchParams({ days: String(d), ...(code ? { customer: code } : {}) });
  const data = await load(`/org/orders?${query}`);
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const rows = Array.isArray(body?.orders) ? body.orders.filter((o) => isUuid(o?.id)) : [];
  const link = (n) => `/orders?${new URLSearchParams({ days: String(n), ...(code ? { customer: code } : {}) })}`;
  return (
    <main>
      {nav}
      <div className="page-head">
        <h1>Đơn hàng</h1>
        <Link href="/revenue" className="btn btn-quiet">Doanh thu tháng</Link>
      </div>
      <p><small>Đơn đồng bộ từ phần mềm bán hàng của doanh nghiệp. Tạo và sửa đơn vẫn làm ở phần mềm đó; ONE chỉ đọc.</small></p>
      <p>{ORDER_DAYS.map((n, i) => <span key={n}>{i ? " · " : ""}{n === d ? <strong>{n} ngày</strong> : <Link href={link(n)}>{n} ngày</Link>}</span>)}</p>
      <form method="get" action="/orders" className="inline">
        <input type="hidden" name="days" value={String(d)} />
        <label>Mã khách <input name="customer" defaultValue={code} maxLength={100} /></label>
        <button type="submit" className="btn btn-quiet">Lọc</button>
        {code ? <Link href={`/orders?days=${d}`}>Bỏ lọc</Link> : null}
      </form>
      {data.status !== 200 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {body ? (
        <>
          <div className="facts">
            <div className="fact">
              <span className="fact-label">Đơn trong {d} ngày</span>
              <span className="fact-value">{int(body.count).toLocaleString("vi-VN")}</span>
              <span className="fact-note">{int(body.customers).toLocaleString("vi-VN")} khách{int(body.cancelled) > 0 ? ` · ${int(body.cancelled)} đơn hủy không tính` : ""}</span>
            </div>
            <div className="fact">
              <span className="fact-label">Tổng tiền</span>
              <span className="fact-value">{vnd(body.total_minor)}</span>
              <span className="fact-note">Trung bình {vnd(body.average_minor)} / đơn</span>
            </div>
          </div>
          <section className="panel rev-block" aria-label="Đơn gần đây">
            <div className="panel-head"><h2>Đơn gần đây</h2></div>
            {rows.length === 0 ? <p className="empty">Không có đơn nào trong khoảng này. Nếu vừa thêm nguồn dữ liệu, bấm Đồng bộ ở trang Nguồn dữ liệu.</p> : (
              <table>
                <thead><tr><th scope="col">Số đơn</th><th scope="col">Ngày</th><th scope="col">Khách</th><th scope="col">Kênh</th><th scope="col">Trạng thái</th><th scope="col">Tiền</th></tr></thead>
                <tbody>
                  {rows.map((o) => (
                    <tr key={o.id}>
                      <td>{text(o.code)}</td>
                      <td>{vn(o.ordered_at)}</td>
                      <td>{o.customer_code ? <Link href={`/orders?${new URLSearchParams({ days: String(d), customer: o.customer_code })}`}>{text(o.customer) || text(o.customer_code)}</Link> : (text(o.customer) || "—")}</td>
                      <td>{text(o.channel) || "—"}</td>
                      <td>{o.cancelled ? <span className="badge state-bad">Đã hủy</span> : (text(o.status) || "—")}</td>
                      <td>{vnd(o.total_minor)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {body.truncated ? <p><small>Chỉ hiện 200 đơn mới nhất; số tổng ở trên vẫn tính đủ.</small></p> : null}
          </section>
        </>
      ) : null}
    </main>
  );
}
