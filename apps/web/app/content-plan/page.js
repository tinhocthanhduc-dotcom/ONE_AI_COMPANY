import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { CHANNEL_LABELS, MAX_KEYWORD, MAX_TOPIC, STATE_LABELS, validMonth, vnMonth } from "../lib/contentplan.mjs";
import { formatVnd, number, text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-050 (ADR-0006 D5): monthly content calendar. The API builds the plan and computes every
// result; nothing on this page posts anything. Posts are prepared from Marketing reports.

function searchCell(search) {
  if (!search) return "—";
  return ["days_7", "days_30"].map((key) => {
    const s = search[key];
    if (!s) return null;
    const label = key === "days_7" ? "7 ngày" : "30 ngày";
    return <div key={key}>{label}: {number(s.clicks)} nhấp / {number(s.impressions)} hiển thị{s.complete ? "" : " (chưa đủ ngày)"}</div>;
  });
}

function facebookCell(fb) {
  if (!fb) return null;
  const extra = [fb.views === null || fb.views === undefined ? null : `${number(fb.views)} lượt xem`,
    fb.clicks === null || fb.clicks === undefined ? null : `${number(fb.clicks)} nhấp`].filter(Boolean).join(" · ");
  return <div>Facebook: {number(fb.reactions)} cảm xúc · {number(fb.comments)} bình luận · {number(fb.shares)} chia sẻ{extra ? ` · ${extra}` : ""}</div>;
}

export default async function ContentPlan({ searchParams }) {
  const { ok, error, month: asked } = await searchParams;
  const month = validMonth(asked) ? asked : vnMonth();
  const me = await load("/me");
  const role = me.body?.role;
  const admin = role === "admin" || role === "owner";
  const plan = admin ? await load(`/org/content-plan?month=${month}`) : { status: 403, body: null };
  const items = plan.status === 200 && Array.isArray(plan.body?.items) ? plan.body.items : [];
  const months = [-1, 0, 1, 2].map((n) => vnMonth(new Date(), n));
  return (
    <main>
      <Nav role={role} ledger={me.body?.ledger === true} />
      <PageHead title={`Lịch nội dung tháng ${text(month)}`} intro="Bài đăng web và mạng xã hội theo tháng; agent Marketing soạn, chủ duyệt rồi mới đăng." />
      <Notice ok={ok} error={error} />
      <p>
        {months.map((m) => <span key={m}>{m === month ? <strong>{m}</strong> : <a href={`/content-plan?month=${m}`}>{m}</a>} </span>)}
      </p>
      {plan.status === 403 ? <p role="alert">Chỉ admin và chủ xem được lịch nội dung (có doanh thu theo chiến dịch).</p> : null}
      {plan.status !== 200 && plan.status !== 403 ? <p role="alert">Không tải được lịch (mã {plan.status}).</p> : null}
      <p>
        Mỗi mục có một mã chiến dịch (ONE-…). Khi soạn bài từ báo cáo Marketing, chọn mục lịch để bài mang mã đó. Kết quả do hệ
        thống tính: nhấp/hiển thị Google của chính trang bài (website), và đơn hàng có ghi mã trong ghi chú. &quot;Đơn có mã&quot; là
        chắc chắn khách dùng mã; không có nghĩa mọi đơn khác không liên quan, và cũng không chứng minh bài làm ra đơn.
      </p>
      {items.length ? (
        <table>
          <thead><tr><th>Ngày</th><th>Kênh</th><th>Chủ đề</th><th>Mã</th><th>Trạng thái</th><th>Kết quả bài</th><th>Đơn có mã</th>{admin ? <th>Sửa</th> : null}</tr></thead>
          <tbody>
            {items.map((i) => (
              <tr key={text(i.id)}>
                <td>{text(i.planned_on)}{i.went_out_on ? <div>đăng {text(i.went_out_on)}</div> : null}</td>
                <td>{CHANNEL_LABELS[i.channel] || text(i.channel)}</td>
                <td>{text(i.topic)}{i.keyword ? <div>từ khóa: {text(i.keyword)}</div> : null}</td>
                <td><code>{text(i.campaign)}</code></td>
                <td>{STATE_LABELS[i.state] || text(i.state)}</td>
                <td>{i.channel === "facebook_page" ? (facebookCell(i.facebook) || (i.went_out_on ? "chưa có số (cần nguồn Facebook Page)" : "—")) : searchCell(i.search)}</td>
                <td>{number(i.orders_with_code)} đơn · {formatVnd(i.revenue_with_code_minor)}</td>
                {admin ? (
                  <td>
                    <form method="post" action="/actions/content-plan-item">
                      <input type="hidden" name="item_id" value={text(i.id)} />
                      <input type="hidden" name="month" value={text(month)} />
                      <input name="planned_on" type="date" defaultValue={text(i.planned_on)} />{" "}
                      <input name="topic" maxLength={MAX_TOPIC} size={24} defaultValue={text(i.topic)} />{" "}
                      <input name="keyword" maxLength={MAX_KEYWORD} size={14} defaultValue={text(i.keyword)} placeholder="từ khóa" />{" "}
                      <select name="status" defaultValue={i.status === "skipped" ? "skipped" : "planned"}>
                        <option value="planned">giữ</option><option value="skipped">bỏ qua</option>
                      </select>{" "}
                      <button type="submit">Lưu</button>
                    </form>
                  </td>
                ) : null}
              </tr>
            ))}
          </tbody>
        </table>
      ) : plan.status === 200 ? <p>Chưa có lịch cho tháng này.</p> : null}

      {admin && plan.status === 200 && !items.length ? (
        <>
          <section>
            <h2>Lập lịch tháng {text(month)}</h2>
            <form method="post" action="/actions/content-plan-create">
              <input type="hidden" name="month" value={text(month)} />
              <p>
                <label>Bài website mỗi tuần <input name="web_per_week" type="number" min={0} max={7} defaultValue={2} /></label>{" "}
                <label>Bài Facebook mỗi tuần <input name="facebook_per_week" type="number" min={0} max={14} defaultValue={3} /></label>{" "}
                <button type="submit">Lập lịch</button>
              </p>
              <p>
                Hệ thống chia đều các ngày còn lại trong tháng, lấy chủ đề từ từ khóa Google có cơ hội (website trước) và sản phẩm bán chạy
                90 ngày (Facebook trước). Chỉ lưu nội bộ, không đăng gì.
              </p>
            </form>
          </section>
        </>
      ) : null}
    </main>
  );
}
