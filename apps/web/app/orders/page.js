import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { Nav } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { int, vnd } from "../lib/revenue.mjs";
import { ORDER_DAYS, customerCode, days as pickDays } from "../lib/salespages.mjs";
import { load } from "../lib/session.js";
import { vnDateTime } from "../lib/datetime.mjs";

export const dynamic = "force-dynamic";


// ONE-116: the latest orders synced from the business's own software (ONE never writes orders back).
export default async function Orders({ searchParams }) {
  const { days: rawDays, customer: rawCustomer } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const nav = <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />;
  if (role !== "admin" && role !== "owner") {
    return <main>{nav}<h1>Đơn hàng</h1><p role="alert">Chỉ admin và chủ xem được đơn hàng.</p></main>;
  }
  const d = pickDays(rawDays);
  const code = customerCode(rawCustomer);
  const query = new URLSearchParams({ days: String(d), ...(code ? { customer: code } : {}) });
  const data = await load(`/org/orders?${query}`);
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const rows = Array.isArray(body?.orders) ? body.orders.filter((o) => isUuid(o?.id)) : [];
  // ONE-167: marketplace orders keep their recipient sealed; it opens one order at a time on /orders/<id> (audited).
  const withRecipient = role === "owner" && rows.some((o) => o.has_recipient === true);
  const link = (n) => `/orders?${new URLSearchParams({ days: String(n), ...(code ? { customer: code } : {}) })}`;
  return (
    <main>
      {nav}
      <PageHead title="Đơn hàng" intro="Đơn đồng bộ từ phần mềm bán hàng của doanh nghiệp. Tạo và sửa đơn vẫn làm ở phần mềm đó; ONE chỉ đọc." />
      <nav aria-label="Khoảng thời gian" className="chips filter">{ORDER_DAYS.map((n) => <Link key={n} href={link(n)} className="chip" aria-current={n === d ? "true" : undefined}>{n} ngày</Link>)}</nav>
      <form method="get" action="/orders" className="inline filter-form">
        <input type="hidden" name="days" value={String(d)} />
        <label>Mã khách <input name="customer" defaultValue={code} maxLength={100} /></label>
        <button type="submit" className="btn btn-quiet">Lọc</button>
        {code ? <Link href={`/orders?days=${d}`}>Bỏ lọc</Link> : null}
      </form>
      <LoadError status={data.status} />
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
          <Panel title="Đơn gần đây">
            {rows.length === 0 ? <p className="empty">Không có đơn nào trong khoảng này. Nếu vừa thêm nguồn dữ liệu, bấm Đồng bộ ở trang Nguồn dữ liệu.</p> : (
              <table>
                <thead><tr><th scope="col">Số đơn</th><th scope="col">Ngày</th><th scope="col">Khách</th><th scope="col">Kênh</th><th scope="col">Trạng thái</th><th scope="col">Tiền</th>{withRecipient ? <th scope="col">Người nhận</th> : null}</tr></thead>
                <tbody>
                  {rows.map((o) => (
                    <tr key={o.id}>
                      <td>{text(o.code)}</td>
                      <td>{vnDateTime(o.ordered_at)}</td>
                      <td>{o.customer_code ? <Link href={`/orders?${new URLSearchParams({ days: String(d), customer: o.customer_code })}`}>{text(o.customer) || text(o.customer_code)}</Link> : (text(o.customer) || "—")}</td>
                      <td>{text(o.channel) || "—"}</td>
                      <td>{o.cancelled ? <span className="badge state-bad">Đã hủy</span> : (text(o.status) || "—")}</td>
                      <td>{vnd(o.total_minor)}</td>
                      {withRecipient ? <td>{o.has_recipient === true ? <Link href={`/orders/${o.id}`}>Xem</Link> : "—"}</td> : null}
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {body.truncated ? <p><small>Chỉ hiện 200 đơn mới nhất; số tổng ở trên vẫn tính đủ.</small></p> : null}
          </Panel>
        </>
      ) : null}
    </main>
  );
}
