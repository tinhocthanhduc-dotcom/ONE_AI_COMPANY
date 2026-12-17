import { count, monthRef, rate, splitChannels } from "../lib/channelboard.mjs";
import { Nav } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { money } from "../lib/quote.mjs";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

function Rows({ rows, content }) {
  return (
    <table>
      <thead>
        <tr>
          <th>Kênh</th>
          {content ? <><th>Bài / video đăng</th><th>Lượt xem video</th></> : null}
          <th>Khách hỏi</th><th>Khách mới có đơn đầu</th><th>Tiền đơn đầu</th><th>Khách mới / khách hỏi (thô)</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.key}>
            <td>{text(r.label)}</td>
            {content ? <><td>{count(r.posts)}</td><td>{count(r.views)}</td></> : null}
            <td>{count(r.inquiries)}</td>
            <td>{count(r.new_customers)}</td>
            <td>{money(r.first_orders_minor)}</td>
            <td>{rate(r.new_customers, r.inquiries)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// ONE-162: one month per marketing channel. Posts and views come from the apps' monthly results; inquiries, new
// customers and first orders from ONE's own inquiries matched with the sales software.
export default async function ChannelBoard({ searchParams }) {
  const { month } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const ref = monthRef(month);
  const r = await load(ref ? `/org/marketing/channels?month=${ref}` : "/org/marketing/channels");
  const body = r.status === 200 && r.body && typeof r.body === "object" ? r.body : null;
  const { content, direct } = splitChannels(body);
  const t = body?.totals ?? {};
  return (
    <main>
      <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title={`Số liệu theo kênh${body ? ` tháng ${text(body.month)}` : ""}`} intro="Mỗi kênh đăng gì, bao nhiêu người xem, bao nhiêu khách hỏi và thành khách mới có đơn đầu." />
      <LoadError status={r.status} forbidden="Chỉ admin/owner xem được." />
      {body ? (
        <>
          <div className="facts">
            <div className="fact"><span className="fact-label">Khách hỏi</span><span className="fact-value">{count(t.inquiries)}</span><span className="fact-note">Ghi trong ONE, mọi nguồn</span></div>
            <div className="fact"><span className="fact-label">Khách mới qua khách hỏi</span><span className="fact-value">{count(t.new_customers)}</span><span className="fact-note">{money(t.first_orders_minor)} đơn đầu</span></div>
            <div className="fact"><span className="fact-label">Khách mới chưa rõ nguồn</span><span className="fact-value">{count(body.unattributed_new_customers)}</span><span className="fact-note">Có đơn đầu nhưng không có khách hỏi nào trong ONE (tổng khách mới {count(body.all_new_customers)})</span></div>
            <div className="fact"><span className="fact-label">Bài / video đã đăng</span><span className="fact-value">{count(t.posts)}</span><span className="fact-note">{body.apps_reported ? `Lượt xem video ${count(t.views)}` : "App Marketing chưa gửi số tháng này"}</span></div>
            {Number.isInteger(body.oa_followers) ? <div className="fact"><span className="fact-label">Người quan tâm Zalo OA</span><span className="fact-value">{count(body.oa_followers)}</span><span className="fact-note">Số app gửi về</span></div> : null}
          </div>
          {body.matching === false ? <p role="alert">Chưa bật ghép khách hỏi với đơn đầu (thiếu khóa băm SĐT/MST): cột khách mới luôn là 0.</p> : null}
          <Panel title="Kênh nội dung">
            <Rows rows={content} content />
            <p><small>Bài / video và lượt xem do app Marketing gửi về theo tháng; dấu – là chưa có số (app chưa gửi, hoặc chưa tách lượt xem theo nền tảng). Khách hỏi tính theo ngày nhận trong tháng; khách mới tính theo ngày đơn đầu trong tháng, nên tỷ lệ khách mới / khách hỏi chỉ là số thô (khách hỏi tháng trước mua tháng này vẫn tính) và có thể quá 100%.</small></p>
          </Panel>
          <Panel title="Khách tự tìm đến">
            <Rows rows={direct} content={false} />
            <p><small>Muốn bớt khách chưa rõ nguồn: khi khách gọi, nhắn Zalo hay ghé cửa hàng, nhân viên ghi khách hỏi trong ONE với đúng nguồn.</small></p>
          </Panel>
          <form method="get" action="/channel-board"><label>Xem tháng <input name="month" type="month" defaultValue={text(body.month)} /></label> <button type="submit">Xem</button></form>
        </>
      ) : null}
    </main>
  );
}
