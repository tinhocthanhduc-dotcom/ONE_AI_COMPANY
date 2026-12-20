import Link from "next/link";
import { month as pickMonth, shiftMonth } from "../lib/goals.mjs";
import { vnDateTime } from "../lib/datetime.mjs";
import { vnToday } from "../lib/forms.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { barWidth, hasAppPl, int, maybeVnd, monthLabel, months, movers, pct, plLines, pushRows, signed, suggestions, vnd } from "../lib/revenue.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

function Movers({ title, group, empty }) {
  const { up, down } = movers(group);
  const Row = ({ r }) => (
    <li className="row">
      <span>{text(r.label) || "(không tên)"}</span>
      <span className={int(r.change_minor) >= 0 ? "badge state-ok" : "badge state-bad"}>{signed(r.change_minor)}</span>
      <small>{vnd(r.before_minor)} → {vnd(r.now_minor)}</small>
    </li>
  );
  return (
    <section className="panel" aria-label={title}>
      <div className="panel-head"><h2>{title}</h2></div>
      {up.length + down.length === 0 ? <p className="empty">{empty}</p> : null}
      {up.length ? <><h3>Tăng nhiều nhất</h3><ul className="rows">{up.map((r, i) => <Row key={`u${i}`} r={r} />)}</ul></> : null}
      {down.length ? <><h3>Giảm nhiều nhất</h3><ul className="rows">{down.map((r, i) => <Row key={`d${i}`} r={r} />)}</ul></> : null}
    </section>
  );
}

// ONE-095 (owner's request 10/12/2026): revenue up/down month by month, where it came from or went, and a
// revenue goal for next month the owner picks (saved as the month's goal on the Goals page; nothing else changes).
export default async function Revenue({ searchParams }) {
  const { ok, error, month: raw } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const nav = <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />;
  if (role !== "admin" && role !== "owner") {
    return <main>{nav}<h1>Doanh thu tháng</h1><p role="alert">Chỉ admin và chủ xem được doanh thu.</p></main>;
  }
  const current = vnToday().slice(0, 7);
  const m = pickMonth(raw) || current;
  const data = await load(`/org/revenue?month=${m}`);
  const push = await load(`/org/sales-push?month=${m}`);
  const pushBody = push.status === 200 && push.body && typeof push.body === "object" ? push.body : null;
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const rows = months(body);
  const max = Math.max(0, ...rows.map((r) => int(r.revenue_minor)));
  const cmp = body?.compare || {};
  const next = body?.next || {};
  const options = suggestions(next);
  const owner = role === "owner";
  const appPl = hasAppPl(rows);
  const lines = plLines(body?.app_pl);
  return (
    <main>
      {nav}
      <PageHead title="Doanh thu tháng" intro="Doanh thu tăng giảm theo tháng, theo khách và sản phẩm, và gợi ý mục tiêu tháng sau.">
        <Link href="/goals" className="btn btn-quiet">Mục tiêu & KPI</Link>
      </PageHead>
      <Notice ok={ok} error={error} />
      <p><Link href={`/revenue?month=${shiftMonth(m, -1)}`}>‹ Tháng trước</Link> · <strong>Tháng {monthLabel(m)}</strong>{m < current ? <> · <Link href={`/revenue?month=${shiftMonth(m, 1)}`}>Tháng sau ›</Link></> : null}</p>
      {data.status === 422 ? <p role="alert">Tháng này nằm ngoài khoảng xem được (24 tháng trước đến tháng này).</p> : null}
      {data.status !== 200 && data.status !== 422 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {body ? (
        <>
          <div className="facts">
            <div className="fact">
              <span className="fact-label">{body.running ? "Doanh thu tới hôm nay" : "Doanh thu cả tháng"}</span>
              <span className="fact-value">{vnd(cmp.now_minor)}</span>
              <span className="fact-note">{body.running ? "So với cùng số ngày tháng trước" : "So với cả tháng trước"}: {vnd(cmp.before_minor)}</span>
            </div>
            <div className="fact">
              <span className="fact-label">Tăng / giảm</span>
              <span className="fact-value">{pct(cmp.change_percent)}</span>
              <span className="fact-note">{signed(cmp.change_minor)}</span>
            </div>
          </div>

          <section className="panel rev-block" aria-label="12 tháng gần nhất">
            <div className="panel-head"><h2>12 tháng gần nhất</h2></div>
            <table>
              <thead><tr><th scope="col">Tháng</th><th scope="col">Doanh thu</th><th scope="col">Đơn</th><th scope="col">Khách</th>{appPl ? <><th scope="col">Lãi gộp (app)</th><th scope="col">Lãi ròng (app)</th></> : null}</tr></thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.month} aria-current={r.month === m ? "true" : undefined}>
                    <th scope="row"><Link href={`/revenue?month=${r.month}`}>{monthLabel(r.month)}</Link></th>
                    <td><span className="meter rev-meter" aria-hidden="true"><span className="meter-bar" style={{ width: `${barWidth(r.revenue_minor, max)}%` }} /></span> {vnd(r.revenue_minor)}</td>
                    <td>{int(r.orders).toLocaleString("vi-VN")}</td>
                    <td>{int(r.customers).toLocaleString("vi-VN")}</td>
                    {appPl ? <><td>{maybeVnd(r.app_gross_minor)}</td><td>{maybeVnd(r.app_net_minor)}</td></> : null}
                  </tr>
                ))}
              </tbody>
            </table>
            <p><small>Từ đơn đã đồng bộ, không tính đơn hủy. Tháng đang chạy chỉ tính tới hôm nay.{appPl ? " Lãi gộp, lãi ròng lấy nguyên từ màn Lãi lỗ của app quản lý; ONE không tính lại." : ""}</small></p>
          </section>

          {lines.length ? (
            <section className="panel rev-block" aria-label="Lãi lỗ tháng theo app quản lý">
              <div className="panel-head"><h2>Lãi lỗ tháng {monthLabel(m)} (theo app quản lý)</h2></div>
              <table>
                <tbody>
                  {lines.map((l) => (
                    <tr key={l.key}>
                      <th scope="row">{l.total ? <strong>{l.label}</strong> : l.label}</th>
                      <td>{l.total ? <strong>{vnd(l.value)}</strong> : vnd(l.value)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p><small>Nguồn: app quản lý{vnDateTime(body.app_pl?.as_of) ? `, số lúc ${vnDateTime(body.app_pl.as_of)}` : ""}. Doanh thu ở đây tính theo hàng đã giao và phiếu dịch vụ, nên có thể khác doanh thu theo đơn ở trên. Sửa số thì sửa trong app.</small></p>
            </section>
          ) : null}

          {pushBody ? (
            <section className="panel rev-block" aria-label="Gọi lại khách cũ và chào khách lớn">
              <div className="panel-head"><h2>Gọi lại khách cũ & chào khách lớn</h2></div>
              <p>Tiền về trong tháng từ các Việc này: <strong>{vnd(pushBody.money_minor)}</strong>{int(pushBody.manual_money_minor) > 0 ? <> · admin tự ghi tay thêm {vnd(pushBody.manual_money_minor)} (không có trong số trên)</> : null}</p>
              <table>
                <thead><tr><th scope="col">Việc</th><th scope="col">Mở trong tháng</th><th scope="col">Đang mở</th><th scope="col">Chuyển báo giá</th><th scope="col">Có đơn</th><th scope="col">Tiền về</th><th scope="col">Không mua</th></tr></thead>
                <tbody>
                  {pushRows(pushBody).map((r) => (
                    <tr key={r.key}>
                      <th scope="row"><Link href="/cases">{r.title}</Link></th>
                      <td>{r.opened}</td><td>{r.open}</td><td>{r.quoted}</td><td>{r.ordered}</td><td>{vnd(r.money)}</td><td>{r.lost || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p><small>Tiền về = tổng đơn mới của khách kể từ lúc mở Việc, tính khi Việc đóng. Mỗi ngày hệ thống tự mở tối đa 10 Việc gọi lại và 5 Việc chào khách lớn; nhân viên tự gọi, ONE không gửi gì.</small></p>
            </section>
          ) : null}

          <div className="home-cols rev-cols">
            <Movers title="Theo khách hàng" group={body.customers} empty="Không có khách nào thay đổi so với tháng trước." />
            <Movers title="Theo sản phẩm" group={body.products} empty="Không có sản phẩm nào thay đổi so với tháng trước." />
          </div>

          {body.running ? (
            <section className="panel rev-block" aria-label="Kế hoạch tháng sau">
              <div className="panel-head"><h2>Kế hoạch tháng {monthLabel(next.month)}</h2></div>
              {Number.isSafeInteger(next.goal_minor) ? <p>Đã đặt mục tiêu doanh thu: <strong>{vnd(next.goal_minor)}</strong>. <Link href={`/goals?month=${text(next.month)}`}>Xem và chia chỉ tiêu</Link></p> : null}
              {options.length === 0 ? <p className="empty">Chưa đủ số liệu 3 tháng gần nhất để gợi ý.</p> : (
                <>
                  <p>Gợi ý tính từ doanh thu 3 tháng gần nhất. {owner ? "Chọn một mức để đặt làm mục tiêu doanh thu tháng sau, rồi chia chỉ tiêu cho từng phòng ở trang Mục tiêu & KPI." : "Chỉ chủ đặt được mục tiêu."}</p>
                  <ul className="rows">
                    {options.map((s) => (
                      <li key={s.key} className="row">
                        <span>{text(s.label)}</span>
                        <strong>{vnd(s.target_minor)}</strong>
                        {owner ? (
                          <form method="post" action="/actions/goals" className="inline">
                            <input type="hidden" name="month" value={text(next.month)} />
                            <input type="hidden" name="op" value="goal" />
                            <input type="hidden" name="key" value="revenue" />
                            <input type="hidden" name="target_minor" value={String(s.target_minor)} />
                            <input type="hidden" name="note" value={`Chọn ở trang Doanh thu tháng: ${text(s.label)}`.slice(0, 300)} />
                            <button type="submit" className="btn btn-quiet">Đặt mục tiêu này</button>
                          </form>
                        ) : null}
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </section>
          ) : null}
        </>
      ) : null}
    </main>
  );
}
