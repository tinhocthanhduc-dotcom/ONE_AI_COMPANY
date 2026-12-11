import { isUuid } from "../lib/api.mjs";
import { SOURCES } from "../lib/inquiries.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { monthRef } from "../lib/newcustomers.mjs";
import { money } from "../lib/quote.mjs";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

function vn(value) {
  if (!value) return "";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" });
}

const n = (v) => (Number.isFinite(Number(v)) ? Number(v) : 0);

// ONE-104: new customers ONE counted last month (first order through an inquiry). The owner leaves out anyone who is
// not really new or not brought by ONE (with a note) and approves once; ONE's fee is computed from that number.
export default async function NewCustomers({ searchParams }) {
  const { month, ok, error } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const ref = monthRef(month);
  const r = await load(ref ? `/org/new-customer-reviews?month=${ref}` : "/org/new-customer-reviews");
  const body = r.status === 200 && r.body && typeof r.body === "object" ? r.body : null;
  const rows = Array.isArray(body?.customers) ? body.customers.filter((c) => isUuid(c?.id)).slice(0, 1000) : [];
  const review = body?.review && typeof body.review === "object" ? body.review : null;
  const owner = role === "owner";
  return (
    <main>
      <Nav role={role} ledger={me.body?.ledger === true} />
      <h1>Duyệt khách mới {body ? `tháng ${text(body.month)}` : ""}</h1>
      <Notice ok={ok} error={error} />
      {r.status === 403 ? <p role="alert">Chỉ admin/owner xem được.</p> : null}
      {r.status !== 200 && r.status !== 403 ? <p role="alert">Không tải được (mã {r.status}).</p> : null}
      {body ? (
        <>
          <p>Khách mới là người hỏi (qua khách hỏi, giới thiệu, quảng cáo, gọi/ghé...) rồi có <strong>đơn đầu tiên</strong> trong tháng, ghép theo SĐT/MST. Phí ONE: <strong>{money(body.fee_each_minor)}</strong> mỗi khách mới được duyệt. Tháng không có khách mới nào được duyệt thì không tính phí tháng. Quá 7 ngày kể từ khi có Việc duyệt mà chưa duyệt thì ONE tự duyệt cả danh sách.</p>
          {review ? (
            <p>{review.auto_approved ? "ONE tự duyệt (quá 7 ngày chưa duyệt) lúc" : "Đã duyệt lúc"} {vn(review.approved_at)}: <strong>{n(review.approved)}</strong> khách mới (ONE đếm {n(review.counted)}, bỏ {n(review.excluded)}){review.note ? ` · ${text(review.note)}` : ""}. Không sửa được nữa.</p>
          ) : body.ready ? null : <p role="alert">Tháng này chưa chốt: duyệt được từ ngày thứ 3 của tháng sau (chờ đồng bộ đơn cuối tháng).</p>}
          {rows.length === 0 ? <p className="empty">ONE không đếm được khách mới nào trong tháng này.</p> : (
            <form method="post" action="/actions/new-customers">
              <input type="hidden" name="month" value={text(body.month)} />
              <table>
                <thead><tr><th>Bỏ</th><th>Khách</th><th>Nguồn</th><th>Đơn đầu</th></tr></thead>
                <tbody>
                  {rows.map((c) => (
                    <tr key={c.id}>
                      <td>{review ? (c.excluded ? "Đã bỏ" : "") : <input type="checkbox" name="excluded" value={c.id} aria-label={`Bỏ ${text(c.name)}`} disabled={!owner || !body.ready} />}</td>
                      <td>{text(c.name)}</td>
                      <td>{SOURCES[c.source] || text(c.source)}</td>
                      <td>{vn(c.first_order_at)} · {money(c.first_order_minor)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {review ? null : owner && body.ready ? (
                <>
                  <label>Lý do bỏ (bắt buộc nếu bỏ ai) <input name="note" maxLength={300} /></label>{" "}
                  <button type="submit">Duyệt {rows.length} khách (trừ người đã đánh dấu bỏ)</button>
                </>
              ) : owner ? null : <p>Chỉ owner duyệt được.</p>}
            </form>
          )}
        </>
      ) : null}
    </main>
  );
}
