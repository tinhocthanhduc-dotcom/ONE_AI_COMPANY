import Link from "next/link";
import { zaloManyLabel } from "./aistaff.mjs";

// ONE-210: "Tiền chờ anh/chị quyết". The owner reads the messages in the card, unticks any, then one button hands the
// ticked ones to the app (same action and rules as the "AI làm thay" page). ONE itself sends nothing.
function Card({ c, back }) {
  return (
    <li className="my-card">
      <div className="my-card-top">
        <h3 className="my-card-title">{c.title}: {c.count} {c.calls ? "khách" : "tin sẵn sàng"}</h3>
        {c.sum ? <strong>{c.sum}</strong> : null}
      </div>
      {c.stale ? <p className="note-warn">Số liệu dừng {c.syncedAt ? `từ ${c.syncedAt}` : "đã lâu"}, khách có thể đã trả hoặc đã mua rồi. <Link href="/sources">Cập nhật nguồn dữ liệu</Link> trước khi {c.calls ? "gọi" : "gửi"}.</p> : null}
      {c.count ? (
        <form method="post" action="/actions/ai-staff" className="money-form">
          <input type="hidden" name="op" value="decide" />
          <input type="hidden" name="back" value={back} />
          <details>
            <summary>{c.calls ? "Xem danh sách khách" : `Xem ${c.count} tin`}</summary>
            <ul className="rows">
              {c.items.map((i) => (
                <li key={i.id} className="row">
                  {c.send ? <input type="checkbox" name="id" value={i.id} defaultChecked aria-label={`Chọn tin: ${i.title}`} /> : null}
                  <div className="row-text">
                    <Link href={i.href} className="row-title">{i.title}</Link>
                    {i.amount ? <span className="row-meta">{i.amount}</span> : null}
                    {i.body ? <span className="draft-body">{i.body}</span> : null}
                  </div>
                </li>
              ))}
            </ul>
          </details>
          <div className="my-actions">
            {/* No number on the button: the owner may untick some without the page reloading. */}
            {c.send ? <button type="submit" name="decision" value="zalo" className="btn">{zaloManyLabel(0)}</button> : null}
            <Link href={c.href} className={c.calls ? "btn" : "btn btn-quiet"}>{c.calls ? "Gọi và ghi kết quả" : "Sửa từng tin"}</Link>
          </div>
        </form>
      ) : <div className="my-actions"><Link href={c.href} className="btn btn-quiet">Mở danh sách tin</Link></div>}
      {c.more ? <p className="row-meta">Còn {c.more} tin nữa, hiện ra sau khi gửi đợt này.</p> : null}
      {c.notes.length ? <ul className="money-notes">{c.notes.map((n) => <li key={n}>{n}</li>)}</ul> : null}
    </li>
  );
}

export function MoneyCards({ cards, status, back = "home" }) {
  return (
    <section className="money-cards" aria-labelledby="h-money">
      <h2 id="h-money">Tiền chờ anh/chị quyết</h2>
      {cards === null ? <p role="alert">Không tải được các thẻ quyết (mã {status}).</p>
        : cards.length === 0 ? <p className="empty">Không có tin hay cuộc gọi nào chờ. AI soạn xong tin mới sẽ hiện ở đây.</p>
          : <ul className="my-cards">{cards.map((c) => <Card key={c.key} c={c} back={back} />)}</ul>}
    </section>
  );
}
