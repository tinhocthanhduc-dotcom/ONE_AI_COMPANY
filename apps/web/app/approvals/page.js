import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { ESCALATION } from "../lib/cases.mjs";
import { ROLE_LABELS, WEB_DECIDABLE } from "../lib/forms.mjs";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";
import { vnDateTime } from "../lib/datetime.mjs";

export const dynamic = "force-dynamic";

const ACTIONS = { "ceo.subtask": "CEO đề xuất task con", "outbound.email": "Gửi email ra ngoài", "outbound.wordpress": "Đăng/gỡ bài WordPress", "outbound.facebook_page": "Đăng/xóa bài Facebook Page", "outbound.email_bulk": "Gửi email hàng loạt (Brevo)", "outbound.facebook_message": "Trả lời tin nhắn Messenger", "autonomy.rule": "Quy tắc tự quyền (A+)" };

// ONE-046: publish time as Vietnam time for the owner.
const SOURCES = { sales: "Bán hàng", marketing: "Marketing", customer_care: "Chăm sóc khách" };
// ONE-077: filter chips on top of the cards (?type=); only narrows what is shown.
const FILTERS = { msg: ["Tin gửi khách", ["outbound.email", "outbound.facebook_message"]], post: ["Bài đăng", ["outbound.wordpress", "outbound.facebook_page"]],
  bulk: ["Email hàng loạt", ["outbound.email_bulk"]], task: ["Việc con", ["ceo.subtask"]] };

// ONE-138: a detail line only when it has a value (no empty "Giao cho:" / "Đường dẫn:" rows).
function Item({ label, value, strong = false }) {
  const v = text(value);
  if (!v) return null;
  return <li>{label}: {strong ? <strong>{v}</strong> : v}</li>;
}

// ONE-138: the body of the message or post, only when there is one.
function Body({ value }) {
  const v = text(value);
  return v ? <pre className="content-box">{v}</pre> : null;
}

// ONE-138: what "Duyệt" does for this kind, folded so it does not repeat in full on every card.
function Help({ children }) {
  return <details className="help"><summary>Duyệt nghĩa là gì?</summary><p><small>{children}</small></p></details>;
}

// A one-line heading for the card from the payload (hidden payloads show no content).
function cardTitle(type, p) {
  if (p.hidden) return "Nội dung chỉ admin/owner xem được";
  if (type === "outbound.wordpress" && p.op === "withdraw") return `Gỡ bài WordPress #${Number(p.post_id)}`;
  if (type === "outbound.facebook_page" && p.op === "withdraw") return "Xóa bài Facebook";
  if (type === "outbound.facebook_message") return "Trả lời khách trên Messenger";
  if (type === "autonomy.rule") return "Cho AI tự làm theo quy tắc: nhắc nợ khách cũ";
  const t = text(p.title || p.subject || "").replace(/\s+/g, " ").trim();
  return t ? (t.length > 140 ? `${t.slice(0, 139)}…` : t) : ACTIONS[type] || "Yêu cầu duyệt";
}

export default async function Approvals({ searchParams }) {
  const { ok, error, type } = await searchParams;
  const filter = Object.hasOwn(FILTERS, type) ? type : null;
  const me = await load("/me");
  // ONE-083 (ADR-0007 C04): cases overdue three times wait for the owner too ("Chờ chủ"); admin+ only.
  const exceptionsOnly = type === "exceptions";
  const cases = ["admin", "owner"].includes(me.body?.role) ? await load("/org/cases?view=exceptions") : null;
  const exceptions = cases?.status === 200 && Array.isArray(cases.body?.cases) ? cases.body.cases.filter((c) => isUuid(c?.id)) : [];
  const pending = await load("/org/approvals?status=pending&limit=100");
  const all = pending.status === 200 && Array.isArray(pending.body) ? pending.body.filter((r) => isUuid(r?.id)) : [];
  const rows = filter ? all.filter((r) => FILTERS[filter][1].includes(r.action_type)) : all;
  const admin = ["admin", "owner"].includes(me.body?.role);
  const owner = me.body?.role === "owner";
  // ONE-053 (Founder point 2): the owner sees the whole list of a bulk e-mail, masked, before approving.
  const bulkRows = admin && rows.some((r) => r.action_type === "outbound.email_bulk")
    ? await load("/org/consents?channel=email&status=granted") : null;
  const hints = new Map((Array.isArray(bulkRows?.body?.items) ? bulkRows.body.items : []).map((k) => [k.id, k]));
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title={filter ? `${rows.length} việc chờ duyệt · ${FILTERS[filter][0]}` : all.length ? `${all.length} việc chờ duyệt` : "Chờ duyệt"} intro="Thư, tin nhắn, bài đăng, việc CEO đề xuất và các Việc chờ chủ quyết. Chỉ khi chủ duyệt, ONE mới gửi hoặc chạy." />
      <Notice ok={ok} error={error} />
      {all.length || exceptions.length ? (
        <nav aria-label="Lọc theo loại" className="chips filter">
          <Link href="/approvals" className="chip" aria-current={filter || exceptionsOnly ? undefined : "true"}>Tất cả ({all.length})</Link>
          {exceptions.length ? <Link href="/approvals?type=exceptions" className="chip" aria-current={exceptionsOnly ? "true" : undefined}>Ngoại lệ: Việc chờ chủ ({exceptions.length})</Link> : null}
          {Object.entries(FILTERS).map(([k, [label, types]]) => {
            const n = all.filter((r) => types.includes(r.action_type)).length;
            return n ? <Link key={k} href={`/approvals?type=${k}`} className="chip" aria-current={filter === k ? "true" : undefined}>{label} ({n})</Link> : null;
          })}
        </nav>
      ) : null}
      {exceptionsOnly ? (
        <>
          <p>Việc quá hạn 3 lần, đã dừng nhắc và chờ anh/chị quyết: giao người khác, dời hạn hoặc đóng ở trang Việc.</p>
          {exceptions.length === 0 ? <p className="empty-box">Không có Việc nào chờ chủ. <Link href="/approvals">Về danh sách chờ duyệt</Link></p> : null}
          {exceptions.map((c) => (
            <article key={c.id} className="approval-card">
              <div className="card-meta"><span>{ESCALATION[c.escalation] || "Chờ chủ xử lý"}</span><span>{text(c.department_name || c.department)}</span></div>
              <h2><Link href={`/cases/${c.id}`}>{text(c.title)}</Link></h2>
              <p>Người phụ trách: {text(c.assignee_label) || "chưa giao"}</p>
            </article>
          ))}
        </>
      ) : null}
      {exceptionsOnly ? null : <>
      {pending.status !== 200 ? <p role="alert">Không tải được danh sách (mã {pending.status}).</p> : null}
      {rows.length === 0 && pending.status === 200 ? <p className="empty-box">Không có việc nào chờ duyệt{filter ? " ở mục này" : ""}. Agent soạn xong sẽ hiện ở đây. <Link href="/">Về trang chủ</Link></p> : null}
      {rows.map((r) => {
        const p = r.action_payload && typeof r.action_payload === "object" ? r.action_payload : {};
        return (
          <article key={r.id} id={r.id} className="approval-card">
            <div className="card-meta"><span>{ACTIONS[r.action_type] || text(r.action_type)}</span>{vnDateTime(r.created_at) ? <span>Tạo {vnDateTime(r.created_at)}</span> : null}</div>
            <h2>{cardTitle(r.action_type, p)}</h2>
            {r.action_type === "ceo.subtask" ? (
              <ul>
                <Item label="Tiêu đề" value={p.title} />
                <Item label="Giao cho" value={ROLE_LABELS[p.role_key] || p.role_key} />
                <Item label="Mô tả" value={p.brief} />
                <Item label="Ưu tiên" value={p.priority} />
              </ul>
            ) : r.action_type === "outbound.email" ? (
              p.hidden ? <p>Nội dung thư chỉ admin/owner xem được.</p> : (
                <>
                  <ul>
                    <li>Gửi tới: <strong>{text(p.to)}</strong></li>
                    <li>Tiêu đề: {text(p.subject) || "(trống, hệ thống dùng tiêu đề mặc định)"}</li>
                    {p.source && typeof p.source === "object" ? <li>Từ bản nháp: {SOURCES[p.source.kind] || text(p.source.kind)} #{Number(p.source.draft_index) + 1}</li> : null}
                  </ul>
                  <Body value={p.body} />
                  <Help>Duyệt = cho phép gửi thật đúng nội dung trên, một lần (khi kênh email đang bật). Muốn sửa thì từ chối rồi chuẩn bị lại từ báo cáo. Nếu báo xung đột: đã đủ hạn mức thư/ngày, thư giống hệt đã gửi trong 24 giờ, hoặc nội dung không hợp lệ.</Help>
                </>
              )
            ) : r.action_type === "outbound.wordpress" ? (
              p.hidden ? <p>Nội dung bài chỉ admin/owner xem được.</p> : p.op === "withdraw" ? (
                <p>Gỡ bài WordPress #{Number(p.post_id)} về <strong>nháp</strong> (không xóa). Duyệt = worker chuyển bài này về nháp trên site.</p>
              ) : (
                <>
                  <ul>
                    <Item label="Tiêu đề" value={p.title} strong />
                    <li>Đăng lúc: {p.publish_at ? vnDateTime(p.publish_at) || text(p.publish_at) : "ngay khi duyệt"}</li>
                    <Item label="Đường dẫn" value={p.slug} />
                    {p.source && typeof p.source === "object" ? <li>Từ bản nháp: {SOURCES[p.source.kind] || text(p.source.kind)} #{Number(p.source.draft_index) + 1}</li> : null}
                  </ul>
                  <Body value={p.body} />
                  <Help>Duyệt = cho phép đăng đúng bài trên lên WordPress của cửa hàng (hẹn giờ thì WordPress tự đăng đúng giờ). Đổi ý sau khi đã đẩy lên: vào trang Gửi đi bấm Gỡ bài. Nếu báo xung đột: chưa kết nối WordPress, giờ đăng còn dưới 10 phút, đủ hạn mức bài/ngày hoặc bài giống hệt đã đăng trong 24 giờ.</Help>
                </>
              )
            ) : r.action_type === "outbound.facebook_page" ? (
              p.hidden ? <p>Nội dung bài chỉ admin/owner xem được.</p> : p.op === "withdraw" ? (
                <p><strong>Xóa</strong> bài Facebook {text(p.post_id)} khỏi Page (Facebook không có nháp, không khôi phục được). Duyệt = worker xóa bài này.</p>
              ) : (
                <>
                  <ul>
                    <li>Đăng lúc: {p.publish_at ? vnDateTime(p.publish_at) || text(p.publish_at) : "ngay khi duyệt"}</li>
                    {p.source && typeof p.source === "object" ? <li>Từ bản nháp: {SOURCES[p.source.kind] || text(p.source.kind)} #{Number(p.source.draft_index) + 1}</li> : null}
                  </ul>
                  <Body value={p.message} />
                  <Help>Duyệt = cho phép đăng đúng nội dung trên lên Facebook Page của cửa hàng (hẹn giờ thì Facebook tự đăng đúng giờ, thấy ở mục Bài đã lên lịch). Nếu báo xung đột: chưa kết nối Facebook, giờ đăng còn dưới 20 phút, đủ hạn mức bài/ngày hoặc bài giống hệt đã đăng trong 24 giờ.</Help>
                </>
              )
            ) : r.action_type === "outbound.facebook_message" ? (
              p.hidden ? <p>Nội dung tin chỉ admin/owner xem được.</p> : (
                <>
                  <ul>
                    <li>Trả lời một khách đã nhắn Page (tin của khách xem ở trang <Link href="/support">CSKH</Link>, mục Messenger)</li>
                    {p.source && typeof p.source === "object" ? <li>Từ bản nháp: {SOURCES[p.source.kind] || text(p.source.kind)} #{Number(p.source.draft_index) + 1}</li> : null}
                  </ul>
                  <Body value={p.message} />
                  <Help>Duyệt = cho phép gửi đúng tin trên cho khách đó qua Messenger của Page, một lần. Chỉ gửi được trước giờ hết hạn (24 giờ từ tin cuối của khách). Nếu báo xung đột: chưa kết nối Facebook, đã hết cửa sổ 24 giờ, đủ hạn mức tin/ngày hoặc tin giống hệt đã gửi cho khách này trong 24 giờ.</Help>
                </>
              )
            ) : r.action_type === "outbound.email_bulk" ? (
              p.hidden ? <p>Nội dung thư chỉ admin/owner xem được.</p> : (
                <>
                  <ul>
                    <li>Số người nhận: <strong>{Array.isArray(p.consent_ids) ? p.consent_ids.length : 0}</strong> (lấy từ Sổ đồng ý lúc tạo; ai rút đồng ý trước giờ gửi sẽ được bỏ qua)</li>
                    <li>Tiêu đề: <strong>{text(p.subject)}</strong></li>
                    {p.source && typeof p.source === "object" ? <li>Từ bản nháp: {SOURCES[p.source.kind] || text(p.source.kind)} #{Number(p.source.draft_index) + 1}</li> : null}
                  </ul>
                  <details>
                    <summary>Xem danh sách người nhận (đã che)</summary>
                    <ol>{(Array.isArray(p.consent_ids) ? p.consent_ids : []).map((id) => {
                      const k = hints.get(id);
                      return <li key={String(id)}>{k ? `${text(k.address_hint)}${k.label ? ` · ${text(k.label)}` : ""}` : "(đã rút đồng ý hoặc không hiển thị, sẽ bị bỏ qua nếu không còn đồng ý)"}</li>;
                    })}</ol>
                  </details>
                  <pre className="content-box">{text(p.body)}{"\n\n--\n"}{text(p.footer)}{"\n\n"}Bạn nhận thư này vì đã đồng ý nhận tin… Để từ chối nhận mọi thư quảng cáo, mở liên kết: (liên kết riêng của từng người)</pre>
                  <Help>Duyệt = cho phép gửi đúng thư trên, mỗi người một thư, qua tài khoản Brevo của cửa hàng. Nếu báo xung đột: chưa kết nối Brevo, kết nối đã đổi, hoặc vượt hạn mức số người nhận/ngày.</Help>
                </>
              )
            ) : r.action_type === "autonomy.rule" ? (
              <>
                <ul>
                  <li>Loại: <strong>Nhắc nợ khách cũ</strong> (mẫu tin AI soạn ở trang <Link href="/ai-staff">AI làm thay</Link>)</li>
                  <li>Kênh: <strong>{p.channel === "dry_run" ? "Chạy thử (ONE chỉ ghi lại, anh/chị vẫn tự gửi)" : p.channel === "app_zalo" ? "GỬI THẬT qua Zalo tới khách, qua app bán hàng" : text(p.channel)}</strong></li>
                  <li>Tối đa <strong>{Number(p.daily_limit) || 0}</strong> tin/ngày, khoản nợ đến <strong>{(Number(p.max_amount_minor) || 0).toLocaleString("vi-VN")} đ</strong></li>
                  <li>Giờ gửi: {Number(p.send_from_hour) || 0}h–{Number(p.send_to_hour) || 0}h (theo múi giờ của doanh nghiệp), hiệu lực {Number(p.valid_days) || 0} ngày từ lúc duyệt</li>
                  <li>Mẫu tin: {p.templates && typeof p.templates === "object" ? Object.keys(p.templates).length : 0} mẫu, khóa theo nội dung hiện tại (đổi mẫu là quy tắc tự dừng)</li>
                </ul>
                {p.channel === "app_zalo" ? <p className="note-warn">Duyệt xong, khách <strong>nhận tin nhắc nợ thật</strong> mà ONE không hỏi lại từng tin. Quy tắc tự dừng khi có khách phàn nàn, xin ngừng nhận tin, 3 tin lỗi trong 24 giờ hoặc Kiểm soát nêu cảnh báo.</p> : null}
                <Help>Duyệt = cho AI tự làm các tin nhắc nợ trong giới hạn trên mà không hỏi từng tin. Nếu báo xung đột ở quy tắc gửi thật: app bán hàng chưa sẵn sàng, xem lý do ở trang AI làm thay › Tự quyền. Chạm hạn mức ngày, hết hạn hay đổi mẫu thì quy tắc tự dừng; muốn chạy lại phải duyệt quy tắc mới. Dừng bất cứ lúc nào ở trang AI làm thay.</Help>
              </>
            ) : <p>{text(JSON.stringify(p)).slice(0, 2000)}</p>}
            <p className="card-foot"><small>{vnDateTime(r.expires_at) ? `Hết hạn: ${vnDateTime(r.expires_at)}` : null}{vnDateTime(r.expires_at) && isUuid(r.task_id) ? " · " : null}{isUuid(r.task_id) ? <><Link href={`/tasks/${r.task_id}`}>Xem báo cáo gốc</Link> (muốn sửa: từ chối rồi soạn lại từ báo cáo)</> : null}</small></p>
            {!WEB_DECIDABLE.includes(r.action_type) ? <p>Loại này chỉ xem trên web; duyệt bằng quy trình riêng sau khi xem đủ nội dung.</p> : r.action_type.startsWith("outbound.") && !owner ? <p>Chỉ chủ (owner) duyệt được việc gửi ra ngoài.</p> : r.action_type.startsWith("autonomy.") && !owner ? <p>Chỉ chủ (owner) duyệt được quy tắc tự quyền.</p> : admin ? ["approved", "rejected"].map((d) => (
              <form key={d} method="post" action="/actions/approval-decide" className="decide">
                <input type="hidden" name="approval_id" value={r.id} />
                <input type="hidden" name="decision" value={d} />
                <button type="submit" className={d === "approved" ? "btn-big" : "btn-danger"}>{d === "approved" ? "Duyệt" : "Từ chối"}</button>
              </form>
            )) : <p>Chỉ admin/owner duyệt được.</p>}
          </article>
        );
      })}
      </>}
    </main>
  );
}
