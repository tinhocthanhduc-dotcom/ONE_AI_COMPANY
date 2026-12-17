import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { vnDateTime, vnTime } from "../lib/datetime.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";
import { CHANNELS, FILTERS, MASTER, STATUS, countBy, filterKey, pick, reason } from "../lib/sendswitches.mjs";

export const dynamic = "force-dynamic";

const n = (v) => (Number.isFinite(Number(v)) ? Number(v) : 0);

// One switch: a form with one button (no client JS). Only the owner gets the button; others see the state.
function Switch({ kind, label, on, held, owner }) {
  const state = held ? "Dừng (tổng)" : on ? "Đang bật" : "Tạm dừng";
  if (!owner) return <span className={`badge ${held ? "state-bad" : on ? "state-ok" : ""}`}>{state}</span>;
  return (
    <form method="post" action="/actions/send-switch" className="switch-form">
      <input type="hidden" name="kind" value={kind} />
      <input type="hidden" name="enabled" value={on ? "0" : "1"} />
      <button type="submit" className={`switch${on && !held ? " on" : ""}${held ? " held" : ""}`} aria-pressed={on ? "true" : "false"} aria-label={`${label}: ${state}. Bấm để ${on ? "tạm dừng" : "bật"}`}>
        <span className="switch-track" aria-hidden="true"><span className="switch-knob" /></span>
        <span>{state}</span>
      </button>
    </form>
  );
}

function SwitchTable({ kinds, today, owner }) {
  return (
    <table className="switch-table">
      <thead><tr><th style={{ width: "28%" }}>Loại tin</th><th style={{ width: "24%" }}>Kênh · app gửi</th><th style={{ width: "16%" }}>Hôm nay</th><th style={{ width: "18%" }}>Công tắc</th><th style={{ width: "14%" }}>Đổi lúc</th></tr></thead>
      <tbody>
        {kinds.map((k) => {
          const rows = today.filter((r) => r?.kind === k.kind);
          const sent = rows.filter((r) => r.status === "sent").length;
          const bad = rows.filter((r) => r.status === "failed").length;
          return (
            <tr key={text(k.kind)}>
              <th scope="row"><div>{text(k.label)}</div><small className="muted">{text(k.note)}</small></th>
              <td>{text(k.channel)}</td>
              <td>{[sent && `${sent} gửi`, bad && `${bad} lỗi`, rows.length - sent - bad && `${rows.length - sent - bad} khác`].filter(Boolean).join(" · ") || "—"}</td>
              <td><Switch kind={k.kind} label={text(k.label)} on={k.enabled === true} held={k.enabled === true && k.effective !== true} owner={owner} /></td>
              <td>{k.changed_at ? vnDateTime(k.changed_at) : <small className="muted">Mặc định</small>}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

// ONE-161: what goes out to customers and to the owner today, and the owner's switches per kind.
// ONE decides; the sales app and the marketing app send, read these switches before each round and report back.
export default async function Messages({ searchParams }) {
  const { xem, ok, error } = await searchParams;
  const me = await load("/me");
  const owner = me.body?.role === "owner";
  const sw = await load("/org/send-switches");
  const day = await load("/org/sent-today");
  const kinds = sw.status === 200 && Array.isArray(sw.body?.kinds) ? sw.body.kinds : [];
  const master = sw.body?.[MASTER]?.enabled !== false;
  const rows = day.status === 200 && Array.isArray(day.body?.rows) ? day.body.rows : [];
  const counts = day.body?.counts ?? {};
  const key = filterKey(xem);
  const shown = pick(rows, key);
  const chips = countBy(rows);
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Tin gửi đi" intro="ONE quyết gửi tin gì cho ai. App Bán hàng và app Marketing chỉ gửi, rồi báo kết quả về đây." />
      <Notice ok={ok} error={error} />
      <LoadError status={sw.status} forbidden="Chỉ admin/owner xem được trang này." />

      {sw.status === 200 ? (
        <section className={`panel master${master ? "" : " stopped"}`} aria-label="Công tắc tổng">
          <div>
            <h2>{master ? "Đang gửi tin cho khách" : "Đã dừng mọi tin gửi khách"}</h2>
            <p className="muted">{master ? "Dừng khẩn cấp khi thấy tin gửi sai. Bản tin sáng cho anh/chị vẫn chạy." : "Tin đang chờ được giữ lại tối đa 24 giờ. Bấm Gửi lại bình thường để tiếp tục."}</p>
          </div>
          {owner ? (
            <form method="post" action="/actions/send-switch">
              <input type="hidden" name="kind" value={MASTER} />
              <input type="hidden" name="enabled" value={master ? "0" : "1"} />
              <button type="submit" className={master ? "btn-danger" : "btn-big"}>{master ? "Dừng tất cả tin gửi khách" : "Gửi lại bình thường"}</button>
            </form>
          ) : null}
        </section>
      ) : null}

      {day.status === 200 ? (
        <div className="facts facts-5">
          <div className="fact"><span className="fact-label">Đã gửi hôm nay</span><span className="fact-value">{n(counts.sent)}</span></div>
          <div className="fact"><span className="fact-label">Chờ gửi</span><span className="fact-value">{n(counts.queued)}</span></div>
          {owner ? (
            <Link href="/ai-staff" className="fact"><span className="fact-label">Chờ anh/chị duyệt</span><span className="fact-value warn">{n(counts.approve)}</span><span className="fact-note">Xem ở AI làm thay</span></Link>
          ) : (
            <div className="fact"><span className="fact-label">Chờ chủ duyệt</span><span className="fact-value warn">{n(counts.approve)}</span></div>
          )}
          <div className="fact"><span className="fact-label">Lỗi</span><span className="fact-value danger">{n(counts.failed)}</span></div>
          <div className="fact"><span className="fact-label">Bị chặn / hủy</span><span className="fact-value">{n(counts.blocked)}</span></div>
        </div>
      ) : null}

      {kinds.length ? (
        <Panel title="Công tắc từng loại tin">
          <p className="muted">Tạm dừng thì tin đang chờ được giữ lại, không xóa. Bật lại trong 24 giờ thì gửi tiếp, quá 24 giờ thì tin quay về chủ. {owner ? "" : "Chỉ chủ được bật/tắt."}</p>
          <h3>Tin cho khách</h3>
          <SwitchTable kinds={kinds.filter((k) => k.audience === "customer")} today={rows} owner={owner} />
          <h3>Tin nội bộ (cho anh/chị)</h3>
          <SwitchTable kinds={kinds.filter((k) => k.audience === "internal")} today={rows} owner={owner} />
          <p className="muted">Email, bài WordPress và Facebook xem ở <Link href="/outbound">Thư và bài chờ gửi</Link>.</p>
        </Panel>
      ) : null}

      <Panel title="Tin hôm nay" actions={
        <nav aria-label="Lọc theo trạng thái" className="chips">
          {Object.entries(FILTERS).map(([k, [label]]) => (
            <Link key={k} href={k === "all" ? "/messages" : `/messages?xem=${k}`} className="chip" aria-current={k === key ? "true" : undefined}>{label} · {chips[k]}</Link>
          ))}
        </nav>
      }>
        <LoadError status={day.status} forbidden="Chỉ admin/owner xem được trang này." />
        {day.status === 200 && shown.length === 0 ? <p className="empty">Chưa có tin nào{key === "all" ? " hôm nay" : " ở mục này"}.</p> : null}
        {shown.length ? (
          <table>
            <thead><tr><th>Giờ</th><th>Loại tin</th><th>Gửi tới</th><th>Kênh</th><th>Trạng thái</th><th>Ghi chú</th></tr></thead>
            <tbody>
              {shown.slice(0, 300).map((r) => {
                const [label, cls] = STATUS[r.status] || [text(r.status), ""];
                const kind = kinds.find((k) => k.kind === r.kind);
                return (
                  <tr key={`${text(r.source)}-${text(r.id)}`}>
                    <td>{vnTime(r.at)}</td>
                    <td>{kind ? text(kind.label) : text(r.kind)}</td>
                    <td>{text(r.to)}{Number.isInteger(r.recipients) ? ` · ${r.recipients} người` : ""}</td>
                    <td>{CHANNELS[r.channel] || text(r.channel)}</td>
                    <td><span className={`badge ${cls}`}>{label}</span></td>
                    <td>{reason(r.reason)}{isUuid(r.case_id) ? <>{r.reason ? " · " : ""}<Link href={`/cases/${r.case_id}`}>Xem Việc</Link></> : null}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        ) : null}
      </Panel>
    </main>
  );
}
