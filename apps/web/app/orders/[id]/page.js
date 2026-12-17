import Link from "next/link";
import { isUuid } from "../../lib/api.mjs";
import { Nav, Notice } from "../../lib/messages.js";
import { PageHead, Panel } from "../../lib/PageParts.js";
import { text } from "../../lib/report.mjs";
import { load } from "../../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-167: the recipient of one marketplace order (name, phone, address as the export showed them). The API opens it
// for the owner only, records each look (capped per day); the owner can erase it for good. Never sent to a model.
export default async function OrderRecipient({ params, searchParams }) {
  const { id } = await params;
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const nav = <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />;
  if (role !== "owner") {
    return <main>{nav}<h1>Người nhận</h1><p role="alert">Chỉ chủ xem được người nhận.</p></main>;
  }
  if (!isUuid(id)) return <main>{nav}<h1>Không tìm thấy</h1><p>Không tìm thấy đơn.</p></main>;
  const r = ok === "erased" ? { status: 404, body: null } : await load(`/org/orders/${id}/recipient`);
  const b = r.status === 200 && r.body && typeof r.body === "object" ? r.body : null;
  return (
    <main>
      {nav}
      <PageHead title={b ? `Người nhận đơn ${text(b.code)}` : "Người nhận"} intro="Thông tin như file xuất của sàn (sàn thường che số điện thoại). Chỉ chủ xem được, mỗi lần xem được ghi lại (tối đa 100 đơn/ngày); thông tin này không gửi cho AI. Đã xóa thì tải lại file cũng không hiện lại." />
      <Notice ok={ok === "erased" ? "recipient_erased" : undefined} error={error} />
      {b ? (
        <Panel title="Người nhận">
          <dl>
            <div><dt>Tên</dt><dd>{text(b.name) || "—"}</dd></div>
            <div><dt>Số điện thoại</dt><dd>{text(b.phone) || "—"}</dd></div>
            <div><dt>Địa chỉ</dt><dd>{text(b.address) || "—"}</dd></div>
          </dl>
          {role === "owner" ? (
            <form method="post" action="/actions/order-recipient-erase">
              <input type="hidden" name="order_id" value={id} />
              <label>Gõ XOA để xóa thông tin người nhận của đơn này: <input name="confirm" size={5} maxLength={10} /></label>
              <button type="submit">Xóa người nhận</button>
            </form>
          ) : null}
        </Panel>
      ) : r.status === 404 ? <p>Đơn này không có thông tin người nhận (đã xóa hoặc file không có).</p>
        : r.status === 429 ? <p role="alert">Đã xem quá 100 đơn trong 24 giờ. Thử lại sau.</p>
        : r.status === 503 ? <p role="alert">Máy chủ chưa có khóa mở thông tin người nhận. Báo người vận hành (ONE_RECIPIENT_PRIVATE_KEY).</p>
          : <p role="alert">Không tải được (mã {r.status}).</p>}
      <p><Link href="/orders">← Đơn hàng</Link></p>
    </main>
  );
}
