import { Nav, Notice } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { MAX_PCT, monthRef, percent, weekRows } from "../lib/effect.mjs";
import { SOURCES } from "../lib/inquiries.mjs";
import { money } from "../lib/quote.mjs";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";
import { vnDate } from "../lib/datetime.mjs";

export const dynamic = "force-dynamic";

const n = (v) => (Number.isFinite(Number(v)) ? Number(v) : 0);
const PROCESSES = ["repurchase", "winback", "upsell"];

function OldCustomers({ data, minControl }) {
  const old = data?.old_customers;
  if (!old) return null;
  const rows = [...PROCESSES.map((p) => [old.processes?.[p]?.title ?? p, old.processes?.[p]]), ["Cộng", old.total]];
  return (
    <table>
      <thead><tr><th>Việc</th><th>Có Việc ONE (khách / mua / tiền mỗi khách)</th><th>Đối chứng, không làm gì</th><th>Tiền thêm nhờ ONE</th></tr></thead>
      <tbody>
        {rows.map(([title, r]) => (r ? (
          <tr key={title}>
            <td>{text(title)}</td>
            <td>{n(r.one?.matured)} / {percent(r.one?.buy_rate)} / {r.one?.money_per_customer_minor == null ? "–" : money(r.one.money_per_customer_minor)}{n(r.one?.customers) > n(r.one?.matured) ? ` (+${n(r.one.customers) - n(r.one.matured)} đang theo dõi)` : ""}</td>
            <td>{n(r.control?.matured)} / {percent(r.control?.buy_rate)} / {r.control?.money_per_customer_minor == null ? "–" : money(r.control.money_per_customer_minor)}{n(r.control?.customers) > n(r.control?.matured) ? ` (+${n(r.control.customers) - n(r.control.matured)} đang theo dõi)` : ""}</td>
            <td>{r.enough ? money(r.extra_minor) : `Chưa đủ mẫu (cần ≥ ${n(minControl)} khách đối chứng)`}</td>
          </tr>
        ) : null))}
      </tbody>
    </table>
  );
}

function Block({ title, data, body }) {
  if (!data) return null;
  const nc = data.new_customers ?? {};
  const sources = Array.isArray(nc.by_source) ? nc.by_source.slice(0, 20) : [];
  const total = data.old_customers?.total;
  return (
    <Panel title={title}>
      <div className="facts">
        <div className="fact"><span className="fact-label">Tiền thêm nhờ ONE (ước tính)</span><span className="fact-value">{money(data.extra_minor)}</span><span className="fact-note">Ước tính thô: khách cũ so với đối chứng (chưa có khoảng tin cậy) + toàn bộ đơn đầu của khách mới</span></div>
        <div className="fact"><span className="fact-label">Khách cũ: tiền thêm</span><span className="fact-value">{total?.enough ? money(total.extra_minor) : "Chưa đủ mẫu"}</span><span className="fact-note">Mua trong {n(body.window_days)} ngày sau khi đến lượt</span></div>
        <div className="fact"><span className="fact-label">Khách mới có đơn đầu</span><span className="fact-value">{n(nc.customers)}</span><span className="fact-note">{money(nc.first_orders_minor)} đơn đầu</span></div>
        <div className="fact"><span className="fact-label">Nợ thu xong qua Việc thu nợ</span><span className="fact-value">{money(data.collections?.money_minor)}</span><span className="fact-note">{n(data.collections?.cases)} khoản, không có đối chứng</span></div>
      </div>
      <h3>Khách cũ: có Việc ONE so với nhóm đối chứng</h3>
      <OldCustomers data={data} minControl={body.min_control} />
      <h3>Khách mới theo nguồn</h3>
      {sources.length === 0 ? <p className="empty">Chưa có khách mới nào có đơn đầu.</p> : (
        <table>
          <thead><tr><th>Nguồn</th><th>Khách mới</th><th>Đơn đầu</th></tr></thead>
          <tbody>{sources.map((s) => <tr key={text(s.source)}><td>{SOURCES[s.source] || text(s.source)}</td><td>{n(s.customers)}</td><td>{money(s.first_orders_minor)}</td></tr>)}</tbody>
        </table>
      )}
    </Panel>
  );
}

// ONE-224: one line per whole week: sales brought in, AI cost, what is left at the gross margin the app sent.
function Weeks({ data }) {
  const rows = weekRows(data);
  if (!rows.length) return null;
  const last = rows[0];
  return (
    <Panel title="Theo tuần">
      <div className="facts">
        <div className="fact"><span className="fact-label">Còn lại tuần {last.label}</span><span className="fact-value">{last.net == null ? "Chưa tính được" : money(last.net)}</span><span className="fact-note">{data.gross_percent == null ? "App bán hàng chưa gửi lãi gộp tháng" : `Bán thêm × lãi gộp ${n(data.gross_percent)}% (tháng ${text(data.gross_month)}) − tiền AI`}</span></div>
        <div className="fact"><span className="fact-label">Anh thao tác trên ONE</span><span className="fact-value">{last.minutes} phút</span><span className="fact-note">Ít nhất: chỉ tính lúc bấm, không tính lúc chỉ xem</span></div>
      </div>
      <table>
        <thead><tr><th>Tuần</th><th>Khách cũ</th><th>Khách mới</th><th>Tiền AI</th><th>Còn lại</th><th>Nợ thu qua Việc</th><th>Phút của chủ</th></tr></thead>
        <tbody>{rows.map((r) => <tr key={r.from}><td>{r.label}</td><td>{r.old == null ? "Chưa đủ mẫu" : money(r.old)}</td><td>{money(r.fresh)}</td><td>{money(r.ai)}</td><td>{r.net == null ? "–" : <strong>{money(r.net)}</strong>}</td><td>{money(r.collected)}</td><td>{r.minutes}</td></tr>)}</tbody>
      </table>
      <p><small>Khách mới: tiền đơn đầu. Khách cũ: mức mua thêm mỗi khách so với nhóm đối chứng, tính từ khi bắt đầu đo, nhân số khách vừa đủ {n(data.window_days)} ngày trong tuần{data.old_enough ? "" : ` (mới có ${n(data.control_matured)}/${n(data.min_control)} khách đối chứng đủ ngày, chưa tính vào «Còn lại»)`}. Nợ thu được để riêng vì là tiền khách vốn đã nợ.</small></p>
    </Panel>
  );
}

// ONE-155: what ONE brings in money. Old customers: those with a ONE case against a control group that got none
// (same ranks, chosen by a hash); new customers: first orders after an inquiry; debts: closed by collection cases.
export default async function Effect({ searchParams }) {
  const { month, ok, error } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const ref = monthRef(month);
  const [r, weeks] = await Promise.all([load(ref ? `/org/effect?month=${ref}` : "/org/effect"), load("/org/effect/weeks")]);
  const body = r.status === 200 && r.body && typeof r.body === "object" ? r.body : null;
  return (
    <main>
      <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Hiệu quả ONE" intro="ONE mang về bao nhiêu tiền: khách cũ có Việc ONE so với nhóm đối chứng không làm gì, cộng khách mới có đơn đầu." />
      <Notice ok={ok} error={error} />
      <LoadError status={r.status} forbidden="Chỉ admin/owner xem được." />
      {body ? (
        <>
          <p><small>Mỗi lần khách cũ đến lượt mua lại, gọi lại hoặc chào khách lớn, ONE giữ <strong>{n(body.holdout_pct)}%</strong> khách (chọn ngẫu nhiên theo khách, đổi mỗi quý) <strong>không mở Việc</strong> làm nhóm đối chứng. Sau {n(body.window_days)} ngày ONE so số khách mua và tiền mua của hai nhóm. Khách đối chứng cũng không được Agent Bán hàng soạn tin. Nợ vẫn đòi đủ, khách hỏi vẫn trả lời đủ. Mẫu nhỏ thì một đơn lớn có thể đổi kết quả: xem cả tỷ lệ mua.{body.started_at ? ` Bắt đầu đo từ ${vnDate(body.started_at)}.` : " Chưa có khách nào đến lượt."}</small></p>
          {weeks.status === 200 ? <Weeks data={weeks.body} /> : <p role="alert">Không tải được số theo tuần (mã {weeks.status}).</p>}
          <Block title="Từ khi bắt đầu đo" data={body.since_start} body={body} />
          <Block title={`Tháng ${text(body.month)}`} data={body.month_data} body={body} />
          <form method="get" action="/effect"><label>Xem tháng <input name="month" type="month" defaultValue={text(body.month)} /></label> <button type="submit">Xem</button></form>
          {role === "owner" ? (
            <Panel title="Tỷ lệ nhóm đối chứng">
              <form method="post" action="/actions/effect">
                <input type="hidden" name="month" value={text(body.month)} />
                <label>Giữ lại (%) <input name="holdout_pct" type="number" min={0} max={MAX_PCT} defaultValue={n(body.holdout_pct)} required /></label>{" "}
                <button type="submit">Lưu</button>
                <p><small>0 = không đối chứng (mọi khách đủ điều kiện đều có Việc, nhưng không đo được tiền thêm). Tối đa {MAX_PCT}%.</small></p>
              </form>
            </Panel>
          ) : null}
        </>
      ) : null}
    </main>
  );
}
