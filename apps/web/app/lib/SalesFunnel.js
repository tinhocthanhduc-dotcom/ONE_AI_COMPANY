import Link from "next/link";
import { month as pickMonth, shiftMonth } from "./goals.mjs";
import { isUuid } from "./api.mjs";
import { Nav } from "./messages.js";
import { LoadError, PageHead } from "./PageParts.js";
import { ROLE_LABELS, vnToday } from "./forms.mjs";
import { text } from "./report.mjs";
import { int, monthLabel, vnd } from "./revenue.mjs";
import { FUNNELS, lostRows, quoteStatusSummary, rate, syncedQuoteRows } from "./salespages.mjs";
import { load } from "./session.js";

function vn(value) {
  if (!value) return "";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh", dateStyle: "short", timeStyle: "short" });
}

// ONE-116: one sales process (P2 quotes or P1 repurchase): the cases still open and what the month brought.
export async function SalesFunnel({ kind, searchParams }) {
  const f = FUNNELS[kind];
  const { month: raw } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const nav = <Nav role={role} ledger={me.body?.ledger === true} />;
  if (role !== "admin" && role !== "owner") {
    return <main>{nav}<h1>{f.title}</h1><p role="alert">Chỉ admin và chủ xem được trang này.</p></main>;
  }
  const current = vnToday().slice(0, 7);
  const m = pickMonth(raw) || current;
  const quote = kind === "quote";
  const [data, synced] = await Promise.all([
    load(`/org/sales-cases?process=${f.process}&month=${m}`),
    quote ? load(`/org/synced-quotes?month=${m}`) : null,
  ]);
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const rows = Array.isArray(body?.open) ? body.open.filter((r) => isUuid(r?.id)) : [];
  const lost = lostRows(body?.lost);
  // ONE-128: quotes the sales software made this month (read-only).
  const sq = synced?.status === 200 && synced.body && typeof synced.body === "object" ? synced.body : null;
  const sqRows = syncedQuoteRows(sq?.quotes);
  return (
    <main>
      {nav}
      <PageHead title={f.title} intro={`${f.intro} ONE không gửi gì cho khách.`}>
        <Link href="/cases" className="btn btn-quiet">Tất cả Việc</Link>
      </PageHead>
      {quote ? (
        <section className="panel rev-block" aria-label="Báo giá từ app bán hàng">
          <div className="panel-head"><h2>Báo giá từ app bán hàng · tháng {monthLabel(m)}</h2></div>
          <p><Link href={`${f.path}?month=${shiftMonth(m, -1)}`}>‹ Tháng trước</Link>{m < current ? <> · <Link href={`${f.path}?month=${shiftMonth(m, 1)}`}>Tháng sau ›</Link></> : null}</p>
          {synced && synced.status !== 200 ? <p role="alert">Không tải được báo giá từ app (mã {synced.status}).</p> : null}
          {sq ? (
            <>
              <p>{int(sq.count).toLocaleString("vi-VN")} báo giá · đã gửi/khách đồng ý {vnd(sq.sent_minor)} · có mã ONE {int(sq.with_ref)} · đã thành đơn {int(sq.ordered)}{quoteStatusSummary(sq.by_status) ? <><br /><small>{quoteStatusSummary(sq.by_status)}</small></> : null}</p>
              {sqRows.length === 0 ? <p className="empty">Tháng này app bán hàng chưa có báo giá nào (hoặc chưa nối nguồn Báo giá ở trang Nguồn dữ liệu).</p> : (
                <table>
                  <thead><tr><th scope="col">Số báo giá</th><th scope="col">Ngày</th><th scope="col">Khách</th><th scope="col">Tiền (trước VAT)</th><th scope="col">Trạng thái</th><th scope="col">Mã ONE</th><th scope="col">Thành đơn</th></tr></thead>
                  <tbody>
                    {sqRows.map((q) => (
                      <tr key={q.id}>
                        <td>{text(q.number) || "—"}</td>
                        <td>{vn(q.quoted_at)}</td>
                        <td>{text(q.customer) || "—"}{q.customer_code ? <><br /><small>{text(q.customer_code)}</small></> : null}</td>
                        <td>{vnd(q.total_minor)}</td>
                        <td>{q.status}</td>
                        <td>{q.one_ref ? <Link href={`/inquiries#kh-${q.one_ref}`}><code>{q.one_ref}</code></Link> : "—"}</td>
                        <td>{q.order ? <>{text(q.order.code)} · {vnd(q.order.total_minor)}<br /><small>{vn(q.order.ordered_at)}{q.order.by_ref ? " · cùng mã ONE" : " · đơn sau của cùng khách"}</small></> : "Chưa"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              {sq.truncated ? <p><small>Chỉ hiện 300 báo giá mới nhất của tháng.</small></p> : null}
              <p><small>Đọc từ app bán hàng theo lịch đồng bộ; tạo và sửa báo giá vẫn làm trong app. “Thành đơn” = đơn đầu tiên trong {int(sq.order_after_days)} ngày sau báo giá, ưu tiên đơn mang cùng mã ONE, không có thì đơn sau của cùng khách (đơn hủy không tính). Mỗi đơn chỉ tính cho một báo giá: báo giá cùng mã ONE, không có thì báo giá gần nhất trước đơn.</small></p>
            </>
          ) : null}
        </section>
      ) : null}

      {quote ? <h2>Việc báo giá trong ONE</h2> : null}
      <LoadError status={data.status} />
      {body ? (
        <>
          <div className="facts">
            <div className="fact">
              <span className="fact-label">Đang mở</span>
              <span className="fact-value">{int(body.open_now).toLocaleString("vi-VN")}</span>
              {quote ? <span className="fact-note">Giá trị báo giá đang mở: {vnd(body.open_quote_minor)}</span> : null}
            </div>
            <div className="fact">
              <span className="fact-label">Có đơn trong tháng {monthLabel(body.month)}</span>
              <span className="fact-value">{int(body.ordered).toLocaleString("vi-VN")}</span>
              <span className="fact-note">Tiền về: {vnd(body.money_minor)}{int(body.manual_money_minor) > 0 ? ` · ghi tay thêm ${vnd(body.manual_money_minor)}` : ""}</span>
            </div>
            <div className="fact">
              <span className="fact-label">Tỉ lệ chốt</span>
              <span className="fact-value">{rate(body.close_rate_percent)}</span>
              <span className="fact-note">Có đơn / (có đơn + không mua) trong tháng</span>
            </div>
          </div>

          <section className="panel rev-block" aria-label="Đang mở">
            <div className="panel-head"><h2>Đang mở</h2></div>
            {rows.length === 0 ? <p className="empty">{f.empty}</p> : (
              <table>
                <thead><tr><th scope="col">Việc</th><th scope="col">Khách</th><th scope="col">Bước</th>{quote ? <th scope="col">Báo giá</th> : null}<th scope="col">Phụ trách</th><th scope="col">Hạn bước</th></tr></thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.id}>
                      <td><Link href={`/cases/${r.id}`}>{text(r.title)}</Link></td>
                      <td>{text(r.customer) || "—"}</td>
                      <td>{text(r.step_title)}{int(r.escalation) >= 3 ? <> <span className="badge state-warn">Chờ chủ</span></> : null}</td>
                      {quote ? <td>{Number.isSafeInteger(r.quote_minor) ? vnd(r.quote_minor) : "Chưa nhập"}</td> : null}
                      <td>{r.assignee_label ? text(ROLE_LABELS[r.assignee_label] ? `Agent ${ROLE_LABELS[r.assignee_label]}` : r.assignee_label) : "—"}</td>
                      <td>{vn(r.step_due_at)}{r.overdue ? <strong> (quá hạn)</strong> : null}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>

          <section className="panel rev-block" aria-label="Kết quả tháng">
            <div className="panel-head"><h2>Tháng {monthLabel(body.month)}</h2></div>
            <p><Link href={`${f.path}?month=${shiftMonth(m, -1)}`}>‹ Tháng trước</Link>{m < current ? <> · <Link href={`${f.path}?month=${shiftMonth(m, 1)}`}>Tháng sau ›</Link></> : null}</p>
            <p>Mở mới {int(body.opened)} · có đơn {int(body.ordered)} · không mua {int(body.lost_total)}</p>
            {lost.length ? (
              <ul className="rows">
                {lost.map((r) => <li key={r.key} className="row"><span>{text(r.label)}</span><strong>{r.n}</strong></li>)}
              </ul>
            ) : null}
            <p><small>Tiền về = tổng đơn mới của khách kể từ lúc mở Việc, tính khi Việc tự đóng theo dữ liệu đồng bộ. Số admin tự ghi khi đóng tay để riêng.</small></p>
          </section>
        </>
      ) : null}
    </main>
  );
}
