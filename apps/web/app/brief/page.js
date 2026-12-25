import { appNotes, dayPlanLines, workLines, yesterdayLine } from "../lib/apps.mjs";
import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { ESCALATION } from "../lib/cases.mjs";
import { weekLines } from "../lib/effect.mjs";
import { figure } from "../lib/goals.mjs";
import { healthAlert } from "../lib/health.mjs";
import { Nav } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { oneRows } from "../lib/onebrief.mjs";
import { load } from "../lib/session.js";
import { vnDateTime } from "../lib/datetime.mjs";

export const dynamic = "force-dynamic";

const KINDS = { morning: "Bản tin sáng", evening: "Chốt ngày" };
const STATUS = { on_track: "Đạt / đúng hướng", behind: "Chậm", no_target: "Chưa có chỉ tiêu", no_data: "—" };


function CaseList({ title, items }) {
  const rows = Array.isArray(items) ? items.filter((c) => isUuid(c?.id)) : [];
  if (!rows.length) return null;
  return (
    <>
      <h3>{title} ({rows.length})</h3>
      <ul>
        {rows.map((c) => (
          <li key={c.id}><Link href={`/cases/${c.id}`}>{text(c.title)}</Link> · {text(c.assignee) || "chưa giao"} · hạn {vnDateTime(c.step_due_at) || "—"}{ESCALATION[c.escalation] ? ` · ${ESCALATION[c.escalation]}` : ""}</li>
        ))}
      </ul>
    </>
  );
}

// ONE-083: the CEO agent's words about this brief (AI, no figures); the figures below stay from code.
function Summary({ s }) {
  if (!s || typeof s !== "object" || !text(s.headline)) return null;
  const focus = Array.isArray(s.focus) ? s.focus.filter((f) => f && typeof f === "object") : [];
  return (
    <section className="panel" aria-label="CEO tóm tắt">
      <section>
        <h2>CEO tóm tắt: {text(s.headline)}</h2>
        <p>{text(s.summary)}</p>
        {focus.length ? <ol>{focus.map((f, i) => <li key={i}><strong>{text(f.label)}</strong> {text(f.why)}</li>)}</ol> : null}
        <p className="row-meta">Do agent CEO (AI) viết lúc {vnDateTime(s.created_at)}; không chứa số liệu, số liệu xem bên dưới.</p>
      </section>
    </section>
  );
}

function Count({ label, value }) {
  return <li>{label}: <strong>{Number(value) || 0}</strong></li>;
}

// ONE-082 (ADR-0007 C04): the CEO's morning brief (07:45) and end-of-day wrap-up (17:30), computed by code.
// The stored brief is what the company knew at that hour; "Số liệu lúc này" recomputes without storing.
export default async function Brief({ searchParams }) {
  const { kind: rawKind, day: rawDay, live: rawLive } = await searchParams;
  const kind = Object.hasOwn(KINDS, rawKind || "") ? rawKind : "morning";
  const day = typeof rawDay === "string" && /^\d{4}-\d{2}-\d{2}$/.test(rawDay) ? rawDay : null;
  const live = rawLive === "1";
  const me = await load("/me");
  const data = await load(live ? `/org/briefs/live/${kind}` : `/org/briefs?kind=${kind}${day ? `&day=${day}` : ""}`);
  const b = data.status === 200 && data.body?.brief && typeof data.body.brief === "object" ? data.body.brief : null;
  const days = Array.isArray(data.body?.days) ? data.body.days.filter((d) => typeof d === "string" && /^\d{4}-\d{2}-\d{2}$/.test(d)) : [];
  const counts = b?.counts || {};
  const actions = Array.isArray(b?.next_actions) ? b.next_actions : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title={KINDS[kind]} />
      <nav aria-label="Loại bản tin" className="chips filter">{Object.entries(KINDS).map(([k, v]) => <Link key={k} href={`/brief?kind=${k}`} className="chip" aria-current={k === kind && !live ? "true" : undefined}>{v}</Link>)}
        <Link href={`/brief?kind=${kind}&live=1`} className="chip" aria-current={live ? "true" : undefined}>Số liệu lúc này</Link></nav>
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {data.status === 200 && !b ? <p className="empty">Chưa có {KINDS[kind].toLowerCase()} nào. Hệ thống lập lúc {kind === "morning" ? "07:45" : "17:30"} mỗi ngày; xem «Số liệu lúc này» để có ngay.</p> : null}
      {b ? (
        <>
          <p className="row-meta">{live ? "Tính lúc này, không lưu." : `Ngày ${text(b.day)} · lập lúc ${vnDateTime(b.stored_at)}`} Số liệu do hệ thống tính, không qua AI, không gửi đi đâu.</p>
          {kind === "morning" && healthAlert(b.health) ? (<div role="alert"><strong>Hệ thống có vấn đề lúc lập bản tin</strong><ul>{healthAlert(b.health).lines.map((l, i) => <li key={i}>{l}</li>)}</ul><Link href="/health">Xem Sức khỏe hệ thống lúc này</Link></div>) : null}
          {kind === "morning" && weekLines(b.effect_week).length ? (<section className="panel"><h2>ONE mang về tuần trước</h2><ul>{weekLines(b.effect_week).map((l, i) => <li key={i}>{l}</li>)}</ul><Link href="/effect">Xem cách tính</Link></section>) : null}
          {!live ? <Summary s={data.body?.summary} /> : null}
          {kind === "morning" && yesterdayLine(b.yesterday) ? (<section className="panel"><h2>Kết quả hôm qua</h2><p>{yesterdayLine(b.yesterday)}</p></section>) : null}
          {kind === "morning" && dayPlanLines(b.day_plan).length ? (<section className="panel"><h2>Kế hoạch ngày</h2><ul>{dayPlanLines(b.day_plan).map((l, i) => <li key={i}>{l.href ? <Link href={l.href}>{l.text}</Link> : l.text}</li>)}</ul></section>) : null}
          {kind === "morning" && appNotes(b.app_notes).length ? (<section className="panel"><h2>Nhận xét tuần của app</h2>{appNotes(b.app_notes).map((n, i) => <p key={i}><strong>{n.app}</strong> (tuần từ {n.week}): {n.text}</p>)}<p><small>Lời của trợ lý phân tích trong app, ONE giữ nguyên chữ (đã che số điện thoại, email). Số chi tiết xem trong app.</small></p></section>) : null}
          {kind === "morning" && workLines(b.work_today).length ? (<section className="panel"><h2>Việc hôm nay theo kế hoạch</h2><ul>{workLines(b.work_today).map((l, i) => <li key={i}>{l}</li>)}</ul></section>) : null}
          {actions.length ? (<section className="panel"><h2>Nên làm</h2><ol className="actions">{actions.map((a, i) => <li key={i}>{text(a?.text)}</li>)}</ol></section>) : <p>Không có việc cần anh/chị xử lý.</p>}
          {kind === "morning" ? (
            <>
              <section>
                <h2>3 số chính (tháng {text(b.month)})</h2>
                <table>
                  <thead><tr><th>Chỉ số</th><th className="num">Thực tế</th><th className="num">Dự phóng</th><th className="num">Chỉ tiêu</th><th>Trạng thái</th></tr></thead>
                  <tbody>
                    {(Array.isArray(b.headline) ? b.headline : []).map((h) => (
                      <tr key={text(h?.key)}><td>{text(h?.title)}</td><td className="num">{figure(h?.unit, h?.actual)}</td><td className="num">{figure(h?.unit, h?.projected)}</td><td className="num">{figure(h?.unit, h?.target)}</td><td>{STATUS[h?.status] || ""}</td></tr>
                    ))}
                  </tbody>
                </table>
                {oneRows(b.one).length ? (<><h2>Công ty ONE (tháng {text(b.one.month)})</h2><table><tbody>{oneRows(b.one).map(([label, value]) => <tr key={label}><td>{label}</td><td className="num">{value}</td></tr>)}</tbody></table></>) : null}
                {Array.isArray(b.behind) && b.behind.length ? (<><h3>KPI đang chậm</h3><ul>{b.behind.map((k) => <li key={text(k?.key)}>{text(k?.title)}: {figure(k?.unit, k?.actual)} / chỉ tiêu {figure(k?.unit, k?.target)}</li>)}</ul></>) : null}
              </section>
              <section>
                <h2>Việc</h2>
                <ul><Count label="Đang mở" value={counts.open} /><Count label="Quá hạn" value={counts.overdue} /><Count label="Chờ chủ" value={counts.exceptions} /><Count label="Đã báo CEO" value={counts.escalated} /><Count label="Chưa có người phụ trách" value={counts.unassigned} /><Count label="Chờ duyệt" value={counts.approvals} /></ul>
                <CaseList title="Chờ anh/chị xử lý" items={b.exceptions} />
                <CaseList title="Đã báo CEO" items={b.escalated} />
                <CaseList title="Quá hạn khác" items={b.overdue} />
                <CaseList title="Chưa có người phụ trách" items={b.unassigned} />
                {Array.isArray(b.today) && b.today.length ? (<><h3>Còn hạn trong hôm nay</h3><ul>{b.today.map((t, i) => <li key={i}>{text(t?.who) || "chưa giao"} ({text(t?.department)}): {Number(t?.cases) || 0} việc</li>)}</ul></>) : null}
              </section>
            </>
          ) : (
            <>
              <section>
                <h2>Trong ngày</h2>
                <ul><Count label="Việc xong" value={counts.closed} /><Count label="Trong đó trễ hạn" value={counts.closed_late} /><Count label="Bước đã chuyển" value={counts.steps} /><Count label="Nhân viên trả lại" value={counts.declined} /><Count label="Việc mới" value={counts.opened} /><Count label="Còn quá hạn" value={counts.overdue} /><Count label="Đang mở" value={counts.open} /></ul>
                <CaseList title="Tồn cho ngày mai" items={b.carry_over} />
              </section>
            </>
          )}
          {days.length > 1 && !live ? <p>Ngày khác: {days.map((d, i) => <span key={d}>{i ? " · " : ""}<Link href={`/brief?kind=${kind}&day=${d}`}>{d}</Link></span>)}</p> : null}
        </>
      ) : null}
    </main>
  );
}
