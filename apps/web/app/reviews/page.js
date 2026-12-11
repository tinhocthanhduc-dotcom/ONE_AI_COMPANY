import { isUuid } from "../lib/api.mjs";
import { RESULTS } from "../lib/reviewasks.mjs";
import { AskForms } from "../lib/reviewaskviews.js";
import { Nav, Notice } from "../lib/messages.js";
import { money } from "../lib/quote.mjs";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

function vn(value) {
  const d = typeof value === "string" ? new Date(value) : null;
  return d && !Number.isNaN(d.getTime()) ? d.toLocaleDateString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" }) : "";
}

function n(value) {
  return Number(value) || 0;
}

// ONE-101: after an order, staff ask the customer for a Google review and a referral; a referral becomes an inquiry.
// ONE sends nothing: the person asks by phone, Zalo or in person.
export default async function Reviews({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const data = await load("/org/review-asks");
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const s = body?.summary || {};
  const rows = Array.isArray(body?.asks) ? body.asks.filter((a) => isUuid(a?.id)) : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <h1>Đánh giá & giới thiệu</h1>
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {body ? (
        <>
          <p>Sau mỗi đơn 2–14 ngày, hệ thống giao Việc cho nhân viên bán hàng hỏi khách có hài lòng không, xin đánh giá trên Google và xin giới thiệu người quen. Mỗi ngày tối đa <strong>{n(body.per_day) || 10}</strong> Việc, khách mua lần đầu được hỏi trước. Mỗi khách chỉ được hỏi một lần trong {n(body.cool_down_days) || 180} ngày. Người được giới thiệu thành khách hỏi nguồn Giới thiệu.</p>
          <p>90 ngày: đã giao {n(s.opened)} · đã hỏi {n(s.asked)} · khách đánh giá {n(s.reviewed)} · người được giới thiệu {n(s.referrals)} (thành khách mới có đơn: {n(s.referral_new_customers)}) · không hỏi được {n(s.not_asked)} · đang chờ {n(s.pending)}</p>
          <form method="post" action="/actions/reviews" className="my-act">
            <input type="hidden" name="op" value="settings" />
            <label>Link đánh giá Google của cửa hàng (nhân viên gửi cho khách) <input name="review_url" type="url" maxLength={300} defaultValue={typeof body.review_url === "string" ? body.review_url : ""} placeholder="https://g.page/r/.../review" size={50} /></label>
            <button type="submit" className="btn btn-quiet">Lưu link</button>
          </form>
          <h2>Danh sách</h2>
          {rows.length === 0 ? <p className="empty">Chưa có lượt hỏi nào.</p> : (
            <table>
              <thead><tr><th>Khách</th><th>Đơn</th><th>Kết quả</th><th></th></tr></thead>
              <tbody>
                {rows.map((a) => (
                  <tr key={a.id}>
                    <td>{text(a.customer_name)}{a.customer_code ? <><br /><small>Mã {text(a.customer_code)}</small></> : null}</td>
                    <td>{vn(a.order_at)} · {money(a.order_minor)}{a.first_order ? <><br /><small>Đơn đầu tiên</small></> : null}</td>
                    <td>{RESULTS[a.result] || text(a.result)}{a.reviewed ? <><br /><small>Đã đánh giá</small></> : null}{a.referral_inquiry_id ? <><br /><small>Có người được giới thiệu</small></> : null}{a.result_note ? <><br /><small>{text(a.result_note)}</small></> : null}</td>
                    <td>{a.result === "pending" ? <AskForms id={a.id} back="/reviews" /> : null}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <p><small>ONE không tự gọi hay nhắn cho khách. Chỉ xin đánh giá thật, không đổi quà lấy đánh giá.</small></p>
        </>
      ) : null}
    </main>
  );
}
