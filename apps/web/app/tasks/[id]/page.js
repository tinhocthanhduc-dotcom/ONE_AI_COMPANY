import Link from "next/link";
import { notFound } from "next/navigation";
import { isUuid } from "../../lib/api.mjs";
import { reportView, text } from "../../lib/report.mjs";
import { MAX_BODY, MAX_BULK_BODY, MAX_BULK_SUBJECT, MAX_FB_MESSAGE, MAX_LINK, MAX_SUBJECT, MAX_WP_BODY, MAX_WP_TITLE, MAX_MESSENGER, facebookDrafts, messengerDrafts, postableDrafts, sendableDrafts } from "../../lib/outbound.mjs";
import { Nav, Notice } from "../../lib/messages.js";
import { leadReplyDrafts } from "../../lib/leads.mjs";
import { CHANNEL_LABELS, MAX_TOPIC, openItems, vnMonth } from "../../lib/contentplan.mjs";
import { load } from "../../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-042: admin/owner turn a draft into an e-mail request; nothing is sent until an owner approves it.
function Prepare({ row, taskId }) {
  const drafts = sendableDrafts(row);
  if (!drafts.length) return null;
  return (
    <>
      <h3>Gửi email từ bản nháp</h3>
      <p><small>Nhập email người nhận, sửa nội dung nếu cần. Bấm tạo yêu cầu chỉ đưa thư vào trang Chờ duyệt; chủ (owner) duyệt mới gửi.</small></p>
      {drafts.map((d) => (
        <details key={d.index}>
          <summary>Chuẩn bị gửi: {text(d.label)}</summary>
          <form method="post" action="/actions/outbound-prepare">
            <input type="hidden" name="task_id" value={taskId} />
            <input type="hidden" name="report_id" value={row.id} />
            <input type="hidden" name="draft_index" value={d.index} />
            <p><label>Email người nhận <input type="email" name="to" required maxLength={254} /></label></p>
            <p><label>Tiêu đề <input name="subject" defaultValue={d.subject} maxLength={MAX_SUBJECT} size={60} /></label></p>
            <p><label>Nội dung<br /><textarea name="body" defaultValue={d.body} maxLength={MAX_BODY} rows={8} cols={70} required /></label></p>
            <button type="submit">Tạo yêu cầu gửi (chờ chủ duyệt)</button>
          </form>
        </details>
      ))}
    </>
  );
}

// ONE-057 PR2: admin/owner turn a reply to one of ONE's own leads into an e-mail request. The address comes from
// the lead (never typed here); the consent register is checked; nothing is sent until an owner approves it.
function PrepareLeadReply({ row, taskId }) {
  const drafts = leadReplyDrafts(row);
  if (!drafts.length) return null;
  return (
    <>
      <h3>Gửi trả lời khách tiềm năng</h3>
      <p><small>Thư gửi tới đúng địa chỉ khách đã để lại; địa chỉ đã từ chối nhận tin sẽ bị chặn. Sửa nội dung nếu cần. Bấm tạo yêu cầu chỉ đưa thư vào trang Chờ duyệt; chủ (owner) duyệt mới gửi.</small></p>
      {drafts.map((d) => (
        <details key={d.index}>
          <summary>Chuẩn bị gửi: {text(d.label)}</summary>
          <form method="post" action="/actions/one-leads">
            <input type="hidden" name="op" value="reply" />
            <input type="hidden" name="task_id" value={taskId} />
            <input type="hidden" name="lead_id" value={d.leadId} />
            <input type="hidden" name="report_id" value={row.id} />
            <input type="hidden" name="draft_index" value={d.index} />
            <p><label>Tiêu đề <input name="subject" defaultValue={d.subject} maxLength={MAX_SUBJECT} size={60} required /></label></p>
            <p><label>Nội dung<br /><textarea name="body" defaultValue={d.body} maxLength={MAX_BODY} rows={8} cols={70} required /></label></p>
            <button type="submit">Tạo yêu cầu gửi (chờ chủ duyệt)</button>
          </form>
        </details>
      ))}
    </>
  );
}

// ONE-046: admin/owner turn a Marketing draft into a WordPress post; nothing is posted until an owner approves it.
// ONE-050: pick the content calendar item the post fills; its campaign code goes with the post.
function PlanSelect({ items, channel }) {
  const open = openItems(items, channel);
  if (!open.length) return null;
  return (
    <p><label>Mục lịch nội dung ({CHANNEL_LABELS[channel]}) <select name="plan_item_id" defaultValue="">
      <option value="">Không gắn mục lịch (vẫn có mã riêng)</option>
      {open.map((i) => <option key={text(i.id)} value={text(i.id)}>{text(i.planned_on)} · {text(i.topic).slice(0, MAX_TOPIC)} · {text(i.campaign)}</option>)}
    </select></label></p>
  );
}

function PrepareWordPress({ row, taskId, plan }) {
  const drafts = postableDrafts(row);
  if (!drafts.length) return null;
  return (
    <>
      <h3>Đăng WordPress từ bản nháp</h3>
      <p><small>Sửa tiêu đề, nội dung (văn bản thuần, không HTML). Để trống giờ đăng = đăng ngay khi chủ duyệt; nếu hẹn giờ thì cách hiện tại 10 phút đến 30 ngày (giờ Việt Nam). Cần kết nối ở trang Kênh đăng.</small></p>
      {drafts.map((d) => (
        <details key={d.index}>
          <summary>Chuẩn bị đăng: {text(d.title)}</summary>
          <form method="post" action="/actions/wordpress-prepare">
            <input type="hidden" name="task_id" value={taskId} />
            <input type="hidden" name="report_id" value={row.id} />
            <input type="hidden" name="draft_index" value={d.index} />
            <p><label>Tiêu đề <input name="title" defaultValue={d.title} maxLength={MAX_WP_TITLE} size={60} required /></label></p>
            <p><label>Nội dung<br /><textarea name="body" defaultValue={d.body} maxLength={MAX_WP_BODY} rows={12} cols={70} required /></label></p>
            <p><label>Giờ đăng (giờ Việt Nam, để trống = ngay khi duyệt) <input type="datetime-local" name="publish_at" /></label></p>
            <PlanSelect items={plan} channel="wordpress" />
            <button type="submit">Tạo yêu cầu đăng (chờ chủ duyệt)</button>
          </form>
        </details>
      ))}
    </>
  );
}

// ONE-053: admin/owner turn a Marketing draft into one bulk e-mail to every consenting person (≤200).
function PrepareBulk({ row, taskId }) {
  const drafts = postableDrafts(row);
  if (!drafts.length) return null;
  return (
    <>
      <h3>Gửi email hàng loạt từ bản nháp</h3>
      <p><small>Gửi tới mọi người trong Sổ đồng ý còn đồng ý nhận email (tối đa 200 người/lần; người tự đăng ký qua website chưa được gửi). Hệ thống tự thêm nhãn [QC] vào tiêu đề, thông tin cửa hàng và liên kết từ chối nhận ở cuối thư; mỗi người nhiều nhất 1 thư/24 giờ. Cần kết nối Brevo ở trang Kênh đăng.</small></p>
      {drafts.map((d) => (
        <details key={d.index}>
          <summary>Chuẩn bị email hàng loạt: {text(d.title)}</summary>
          <form method="post" action="/actions/bulk-prepare">
            <input type="hidden" name="task_id" value={taskId} />
            <input type="hidden" name="report_id" value={row.id} />
            <input type="hidden" name="draft_index" value={d.index} />
            <p><label>Tiêu đề (không cần gõ [QC]) <input name="subject" defaultValue={d.title.slice(0, MAX_BULK_SUBJECT)} maxLength={MAX_BULK_SUBJECT} size={60} required /></label></p>
            <p><label>Nội dung (văn bản thuần)<br /><textarea name="body" defaultValue={d.body.slice(0, MAX_BULK_BODY)} maxLength={MAX_BULK_BODY} rows={10} cols={70} required /></label></p>
            <button type="submit">Tạo yêu cầu gửi email hàng loạt (chờ chủ duyệt)</button>
          </form>
        </details>
      ))}
    </>
  );
}

// ONE-049: admin/owner turn a Marketing draft into a Facebook Page post; nothing is posted until an owner approves it.
function PrepareFacebook({ row, taskId, plan }) {
  const drafts = facebookDrafts(row);
  if (!drafts.length) return null;
  return (
    <>
      <h3>Đăng Facebook Page từ bản nháp</h3>
      <p><small>Văn bản thuần, tối đa {MAX_FB_MESSAGE} ký tự. Để trống giờ đăng = đăng ngay khi chủ duyệt; nếu hẹn giờ thì cách hiện tại 20 phút đến 29 ngày (giờ Việt Nam). Cần kết nối Facebook ở trang Kênh đăng.</small></p>
      {drafts.map((d) => (
        <details key={d.index}>
          <summary>Chuẩn bị đăng Facebook: {text(d.title)}</summary>
          <form method="post" action="/actions/facebook-prepare">
            <input type="hidden" name="task_id" value={taskId} />
            <input type="hidden" name="report_id" value={row.id} />
            <input type="hidden" name="draft_index" value={d.index} />
            <p><label>Nội dung<br /><textarea name="message" defaultValue={d.message} maxLength={MAX_FB_MESSAGE} rows={10} cols={70} required /></label></p>
            <p><label>Giờ đăng (giờ Việt Nam, để trống = ngay khi duyệt) <input type="datetime-local" name="publish_at" /></label></p>
            <PlanSelect items={plan} channel="facebook_page" />
            <p><label>Link tới website của mình (không bắt buộc, hệ thống thêm mã chiến dịch UTM vào cuối bài) <input type="url" name="link" maxLength={MAX_LINK} size={50} placeholder="https://…" /></label></p>
            <button type="submit">Tạo yêu cầu đăng Facebook (chờ chủ duyệt)</button>
          </form>
        </details>
      ))}
    </>
  );
}

function vnShort(value) {
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh", dateStyle: "short", timeStyle: "short" });
}

// ONE-066: admin/owner turn a Customer Care chat draft into a Messenger reply; nothing is sent until an owner approves it.
function PrepareMessenger({ row, taskId }) {
  const drafts = messengerDrafts(row);
  if (!drafts.length) return null;
  return (
    <>
      <h3>Trả lời Messenger từ bản nháp</h3>
      <p><small>Văn bản thuần, tối đa {MAX_MESSENGER} ký tự. Chỉ gửi được trong 24 giờ từ tin cuối của khách (quy định của Meta); yêu cầu tự hết hạn khi hết giờ. Cần kết nối Facebook ở trang Kênh đăng.</small></p>
      {drafts.map((d) => (
        <details key={d.index}>
          <summary>Chuẩn bị trả lời {text(d.ref)}{d.closes ? ` (hạn ${vnShort(d.closes)})` : ""}</summary>
          <form method="post" action="/actions/messenger-prepare">
            <input type="hidden" name="task_id" value={taskId} />
            <input type="hidden" name="report_id" value={row.id} />
            <input type="hidden" name="draft_index" value={d.index} />
            <p><label>Nội dung<br /><textarea name="message" defaultValue={d.message} maxLength={MAX_MESSENGER} rows={6} cols={70} required /></label></p>
            <button type="submit">Tạo yêu cầu trả lời Messenger (chờ chủ duyệt)</button>
          </form>
        </details>
      ))}
    </>
  );
}

function Report({ view, children }) {
  return (
    <article>
      <h2>{view.kind}: {view.title}</h2>
      <p><small>{view.badge} · chi phí: {view.cost} · {view.createdAt}</small></p>
      <p>{view.summary}</p>
      <ul>{view.items.map((item, i) => <li key={i}><strong>{item.label}</strong> — <span style={{ whiteSpace: "pre-wrap" }}>{item.detail}</span></li>)}</ul>
      {view.sources.length ? (
        <>
          <h3>Nguồn</h3>
          <ol>
            {view.sources.map((s, i) => (
              <li key={i}>
                [{s.id}] {s.title} — {s.href ? <a href={s.href} rel="noopener noreferrer nofollow" target="_blank">{s.url}</a> : <span>{s.url} (link không hợp lệ)</span>}
              </li>
            ))}
          </ol>
        </>
      ) : null}
      {view.notes.length ? <ul>{view.notes.map((n, i) => <li key={i}>{n}</li>)}</ul> : null}
      {children}
    </article>
  );
}

const QUEUEABLE = ["draft", "failed", "blocked", "changes"];
const CANCELLABLE = ["draft", "ready", "failed", "blocked", "changes"];

function Transition({ id, version, to, label }) {
  return (
    <form method="post" action="/actions/task-transition" style={{ display: "inline", marginRight: "1em" }}>
      <input type="hidden" name="task_id" value={id} />
      <input type="hidden" name="version" value={version} />
      <input type="hidden" name="to" value={to} />
      <button type="submit">{label}</button>
    </form>
  );
}

export default async function TaskReports({ params, searchParams }) {
  const { id } = await params;
  const { ok, error } = await searchParams;
  if (!isUuid(id)) notFound();
  const task = await load(`/org/tasks/${id}`);
  if (task.status === 404) notFound();
  const reports = await load(`/org/tasks/${id}/reports`);
  const me = await load("/me");
  const state = task.body?.state;
  const version = Number.isSafeInteger(task.body?.version) ? task.body.version : null;
  const operator = ["operator", "admin", "owner"].includes(me.body?.role);
  const admin = ["admin", "owner"].includes(me.body?.role);
  const rows = reports.status === 200 && Array.isArray(reports.body) ? reports.body : [];
  let plan = [];
  if (admin && rows.some((r) => r?.kind === "marketing")) {
    for (const month of [vnMonth(), vnMonth(new Date(), 1)]) {
      const got = await load(`/org/content-plan?month=${month}`);
      if (got.status === 200 && Array.isArray(got.body?.items)) plan = plan.concat(got.body.items);
    }
  }
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <p><Link href="/tasks">← Danh sách task</Link></p>
      <h1>{text(task.body?.title)}</h1>
      <Notice ok={ok} error={error} />
      <p>Trạng thái: {text(state)}{state === "ready" || state === "running" ? " (worker đang xử lý, tải lại trang sau vài giây)" : ""}</p>
      {operator && version ? (
        <div>
          {QUEUEABLE.includes(state) ? <Transition id={id} version={version} to="ready" label="Đưa vào hàng đợi" /> : null}
          {CANCELLABLE.includes(state) ? <Transition id={id} version={version} to="cancelled" label="Hủy task" /> : null}
        </div>
      ) : null}
      {reports.status !== 200 ? <p role="alert">Không tải được báo cáo (mã {reports.status}).</p> : null}
      {rows.length === 0 && reports.status === 200 ? <p>Chưa có báo cáo, hoặc báo cáo thuộc loại anh/chị không có quyền xem.</p> : null}
      {rows.map((row) => {
        const view = reportView(row);
        return <Report key={view.id} view={view}>{admin ? <><Prepare row={row} taskId={id} /><PrepareWordPress row={row} taskId={id} plan={plan} /><PrepareFacebook row={row} taskId={id} plan={plan} /><PrepareBulk row={row} taskId={id} /><PrepareMessenger row={row} taskId={id} /><PrepareLeadReply row={row} taskId={id} /></> : null}</Report>;
      })}
    </main>
  );
}
