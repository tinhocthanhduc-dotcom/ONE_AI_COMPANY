import { isUuid } from "../lib/api.mjs";
import { BRIEF_APP_STATE, BRIEF_OUTCOME, BRIEF_STATUS } from "../lib/apps.mjs";
import { validMonth, vnMonth } from "../lib/contentplan.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { formatVnd, number, text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-121: ONE hands work (a campaign brief) to a department app; the app makes a draft that a person approves in the
// app, and reports its figures back here. Nothing on this page publishes anything.

const n = (value) => number(value) ?? 0;

function progress(results, goal, key, label) {
  const got = n(results?.[key]);
  return goal ? `${label} ${got}/${goal}` : got ? `${label} ${got}` : null;
}

function figures(m) {
  if (!m || typeof m !== "object") return "—";
  const parts = [
    `${n(m.posts)} bài`,
    `${n(m.inquiries)} khách hỏi`,
    `${n(m.orders)} đơn`,
    m.revenue_minor ? formatVnd(m.revenue_minor) : null,
  ].filter(Boolean);
  return parts.join(" · ");
}

// ONE-134: one shared list of product names, rendered with the hand-typed form; every form's product box uses it.
const PRODUCT_LIST = "brief-products";

function BriefForm({ apps, s, today, products = null }) {
  return (
    <form method="post" action="/actions/app-briefs" className="my-act">
      {products ? <datalist id={PRODUCT_LIST}>{products.map((p) => <option key={p} value={p} />)}</datalist> : null}
      <input type="hidden" name="op" value="create" />
      <p><label>App <select name="app_id">{apps.map((a) => <option key={a.id} value={a.id}>{text(a.name)}</option>)}</select></label></p>
      <p><label>Chủ đề <input name="title" required maxLength={160} size={50} defaultValue={text(s?.title)} /></label></p>
      <p><label>Sản phẩm <input name="products" maxLength={500} size={50} list={PRODUCT_LIST} autoComplete="off" defaultValue={text(s?.products)} /></label> <small>gõ vài chữ để chọn tên trong danh sách hàng; nhiều sản phẩm cách nhau dấu phẩy</small></p>
      <p><label>Ghi chú cho app <input name="note" maxLength={1000} size={50} defaultValue={text(s?.note)} /></label></p>
      <p>
        <label>Mục tiêu khách hỏi <input name="goal_inquiries" type="number" min={0} max={100000} defaultValue={n(s?.goal_inquiries)} /></label>{" "}
        <label>Mục tiêu đơn <input name="goal_orders" type="number" min={0} max={100000} defaultValue={n(s?.goal_orders)} /></label>{" "}
        <label>Ngân sách (đ) <input name="budget" type="number" min={0} step={1000} defaultValue={n(s?.budget_minor)} /> <small>có ngân sách thì chỉ chủ bấm Gửi được</small></label>
      </p>
      <p>
        <label>Từ ngày <input name="start_on" type="date" required defaultValue={text(s?.start_on || today)} /></label>{" "}
        <label>Đến ngày <input name="due_on" type="date" required defaultValue={text(s?.due_on)} /></label>
      </p>
      <p><button type="submit">Tạo nháp</button></p>
    </form>
  );
}

export default async function AppWork({ searchParams }) {
  const { ok, error, month: asked } = await searchParams;
  const month = validMonth(asked) ? asked : vnMonth();
  const me = await load("/me");
  const data = await load(`/org/app-briefs?month=${month}`);
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const hint = body ? await load(`/org/app-briefs/suggest?month=${month}`) : null;
  const suggestions = hint?.status === 200 && Array.isArray(hint.body?.suggestions) ? hint.body.suggestions.slice(0, 3) : [];
  const apps = Array.isArray(body?.apps) ? body.apps.filter((a) => isUuid(a?.id)) : [];
  const briefs = Array.isArray(body?.briefs) ? body.briefs.filter((b) => isUuid(b?.id)) : [];
  const results = Array.isArray(body?.results) ? body.results : [];
  const today = typeof body?.today === "string" ? body.today : "";
  const products = Array.isArray(body?.products) ? [...new Set(body.products.filter((p) => typeof p === "string" && p.trim()))].slice(0, 2000) : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <h1>Giao việc cho app</h1>
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Chỉ quản trị (admin) và chủ xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {body ? (
        <>
          <p>ONE giao chiến dịch cho app phòng ban. App soạn nháp, người duyệt trong app như bình thường. Kết quả (bài đã đăng, khách hỏi, đơn, doanh thu) app gửi về đây và vào KPI phòng Marketing ở trang Mục tiêu & KPI.</p>
          <form method="get" className="my-act"><label>Tháng <input name="month" type="month" defaultValue={month} /></label> <button type="submit">Xem</button></form>

          <section>
            <h2>Yêu cầu đã giao</h2>
            {briefs.length === 0 ? <p className="empty">Chưa có yêu cầu nào trong tháng này.</p> : (
              <table>
                <thead><tr><th>Yêu cầu</th><th>Thời gian</th><th>Tiến độ</th><th>Trạng thái</th><th></th></tr></thead>
                <tbody>
                  {briefs.map((b) => (
                    <tr key={b.id}>
                      <td>{text(b.title)}<br /><small>{text(b.app_name)}{b.products ? ` · ${text(b.products)}` : ""}{n(b.budget_minor) ? ` · ngân sách ${formatVnd(b.budget_minor)}` : ""}</small></td>
                      <td><small>{text(b.start_on)} → {text(b.due_on)}</small></td>
                      <td><small>{[progress(b.results, n(b.goal_inquiries), "inquiries", "Khách hỏi"), progress(b.results, n(b.goal_orders), "orders", "Đơn"),
                        n(b.results?.posts) ? `${n(b.results.posts)} bài` : null, n(b.results?.revenue_minor) ? formatVnd(b.results.revenue_minor) : null].filter(Boolean).join(" · ") || "Chưa có số"}</small></td>
                      <td>{b.outcome ? <strong>Kết quả: {BRIEF_OUTCOME[b.outcome] || text(b.outcome)}</strong> : (BRIEF_STATUS[b.status] || text(b.status))}{b.app_state && !b.outcome ? <><br /><small>{BRIEF_APP_STATE[b.app_state] || text(b.app_state)}</small></> : null}{b.app_ref ? <><br /><small>Mã trong app: {text(b.app_ref)}</small></> : null}</td>
                      <td>
                        {b.status === "draft" ? (
                          <form method="post" action="/actions/app-briefs"><input type="hidden" name="op" value="send" /><input type="hidden" name="brief_id" value={b.id} /><button type="submit">Gửi cho app</button></form>
                        ) : null}
                        {b.status !== "cancelled" && !b.outcome ? (
                          <details>
                            <summary>Hủy</summary>
                            <form method="post" action="/actions/app-briefs"><input type="hidden" name="op" value="cancel" /><input type="hidden" name="brief_id" value={b.id} />
                              <p><small>Lần đồng bộ sau app tạm dừng chiến dịch đã tạo cho yêu cầu này (nếu có). App không xóa bài hay số liệu.</small></p><button type="submit">Hủy yêu cầu</button></form>
                          </details>
                        ) : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>

          <section>
            <h2>Giao việc mới</h2>
            {apps.length === 0 ? (
              <p className="empty">Chưa có app nào được quyền “Nhận việc ONE giao”. Chủ bật quyền này ở Thiết lập › App kết nối.</p>
            ) : (
              <>
                {suggestions.length ? <p>Gợi ý từ hàng bán chạy và từ khóa khách tìm{hint.body?.inquiries_target ? `, chia chỉ tiêu ${n(hint.body.inquiries_target)} khách hỏi của tháng` : ""}. Sửa rồi bấm Tạo nháp.</p> : null}
                {suggestions.map((s, i) => <details key={i}><summary>{text(s.title)}</summary><BriefForm apps={apps} s={s} today={today} /></details>)}
                <details open={suggestions.length === 0}><summary>Tự nhập yêu cầu</summary><BriefForm apps={apps} s={null} today={today} products={products} /></details>
              </>
            )}
          </section>

          <section>
            <h2>Kết quả app gửi về trong tháng</h2>
            {results.length === 0 ? <p className="empty">App chưa gửi kết quả tháng này.</p> : (
              <table>
                <thead><tr><th>Bản ghi trong app</th><th>Số liệu</th></tr></thead>
                <tbody>
                  {results.slice(0, 200).map((r, i) => (
                    <tr key={`${text(r.ext_id)}-${i}`}><td>{text(r.title)}<br /><small>{text(r.app_name)} · {text(r.ext_id)}</small></td><td><small>{figures(r.metrics)}</small></td></tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>
        </>
      ) : null}
    </main>
  );
}
