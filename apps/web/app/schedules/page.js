import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { ROLE_LABELS } from "../lib/forms.mjs";
import { scheduleSpec } from "../lib/schedform.mjs";
import { Field } from "../lib/TaskFields.js";
import { text } from "../lib/report.mjs";
import { OUTCOMES, PERIOD_LABELS, WEEKDAYS } from "../lib/schedule.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-039: schedules that create agent tasks at a local time. Admin/owner only (the API checks).
// A schedule only creates internal tasks; nothing here sends, pays or asks for approval.
const STATUS = { active: "đang bật", paused: "tạm dừng" };

function local(iso) {
  if (typeof iso !== "string") return "—";
  return iso.slice(0, 16).replace("T", " ");
}

export default async function Schedules({ searchParams }) {
  const { ok, error, agent: agentParam, preset } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const admin = role === "admin" || role === "owner";
  const schedules = admin ? await load("/org/schedules") : { status: 403, body: null };
  const agents = admin ? await load("/org/agents") : { status: 403, body: null };
  const rows = schedules.status === 200 && Array.isArray(schedules.body) ? schedules.body : [];
  const active = agents.status === 200 && Array.isArray(agents.body) ? agents.body.filter((a) => a.status === "active") : [];
  const byId = Object.fromEntries((agents.status === 200 && Array.isArray(agents.body) ? agents.body : []).map((a) => [a.id, a]));
  const tz = rows[0]?.timezone;
  return (
    <main>
      <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Lịch chạy tự động" intro="Agent tự chạy theo lịch ngày, tuần, tháng; báo cáo vào Việc đã giao." />
      <Notice ok={ok} error={error} />
      {!admin ? <p role="alert">Chỉ admin và chủ xem được lịch chạy.</p> : null}
      {admin && schedules.status !== 200 ? <p role="alert">Không tải được lịch (mã {schedules.status}).</p> : null}
      {admin ? (
        <>
          <p>
            Đến giờ, hệ thống tạo task cho agent (hoặc việc nhắc cho người tạo lịch). Lịch chỉ tạo việc và báo cáo nội bộ, không
            gửi gì ra ngoài, không chi tiền. Không tạo task khi agent tạm dừng, chưa có hoặc hết ngân sách, task lần trước chưa
            xong, hoặc máy chủ trễ quá 12 giờ. Việc nhắc cũng vậy: đánh dấu xong task nhắc thì lần nhắc sau mới tạo. Giờ theo múi giờ trong Hồ sơ doanh nghiệp{tz ? ` (${text(tz)})` : ""}.
          </p>
          {rows.length === 0 && schedules.status === 200 ? <p className="empty-box">Chưa có lịch nào. Thêm lịch bên dưới để agent tự chạy mỗi ngày, tuần hoặc tháng.</p> : null}
          {rows.length ? <table>
            <thead><tr><th>Tên</th><th>Agent</th><th>Khi nào</th><th>Kỳ dữ liệu</th><th>Lần tới</th><th>Lần trước</th><th>Trạng thái</th><th /></tr></thead>
            <tbody>
              {rows.map((s) => (
                <tr key={text(s.id)}>
                  <td>{text(s.title)}</td>
                  <td>{s.kind === "reminder" ? "Nhắc việc" : ROLE_LABELS[byId[s.agent_id]?.role_key] || text(s.agent_id).slice(0, 8)}</td>
                  <td>{text(s.when)}</td>
                  <td>{s.period ? PERIOD_LABELS[s.period] || text(s.period) : "—"}</td>
                  <td>{local(s.next_run_local)}</td>
                  <td>{s.last_outcome ? `${local(s.last_run_at)} · ${OUTCOMES[s.last_outcome] || text(s.last_outcome)}` : "—"}
                    {s.last_task_id ? <> · <a href={`/tasks/${text(s.last_task_id)}`}>xem task</a></> : null}</td>
                  <td>{STATUS[s.status] || text(s.status)}</td>
                  <td>
                    <form method="post" action="/actions/schedule-status" className="decide">
                      <input type="hidden" name="schedule_id" value={text(s.id)} />
                      <input type="hidden" name="status" value={s.status === "active" ? "paused" : "active"} />
                      <button type="submit">{s.status === "active" ? "Tạm dừng" : "Bật lại"}</button>
                    </form>{" "}
                    <form method="post" action="/actions/schedule-status" className="decide">
                      <input type="hidden" name="schedule_id" value={text(s.id)} />
                      <input type="hidden" name="status" value="deleted" />
                      <button type="submit" className="btn-danger">Xóa</button>
                    </form>
                  </td>
                </tr>
              ))}
            </tbody>
          </table> : null}

          <h2 id="add">Thêm lịch cho agent</h2>
          <AddSchedule agents={active} agentParam={agentParam} preset={preset === "1"} />

          {me.body?.ledger === true ? (
            <form method="post" action="/actions/schedule-create">
              <input type="hidden" name="preset" value="ai-cost-reminder" />
              <p>Nhắc chủ nhập chi phí AI tháng trước vào sổ cái ONE, 8:00 ngày 1 hằng tháng: <button type="submit">Thêm lịch nhắc</button></p>
            </form>
          ) : null}
        </>
      ) : null}
    </main>
  );
}

// ONE-078: step 1 = pick an agent, step 2 = only that agent's fields plus when to run.
function AddSchedule({ agents, agentParam, preset }) {
  const chosen = isUuid(agentParam) ? agents.find((a) => a.id === agentParam) : null;
  const spec = chosen ? scheduleSpec(chosen.role_key) : null;
  if (!chosen || !spec) {
    const usable = agents.filter((a) => isUuid(a?.id) && scheduleSpec(a.role_key));
    return (
      <>
        {agentParam ? <p role="alert">Agent này không còn hoạt động, chọn agent khác.</p> : null}
        <p className="muted">Bước 1. Chọn agent cần chạy theo lịch.</p>
        <div className="agent-grid">
          {usable.map((a) => {
            const s = scheduleSpec(a.role_key);
            return (
              <Link key={a.id} href={`/schedules?agent=${a.id}&preset=1#add`} className="agent-card">
                <span className="agent-name">{s.name} · {text(a.id).slice(0, 8)}</span>
                <span className="agent-desc">{s.preset ? `Gợi ý: ${s.preset.title}` : s.desc}</span>
              </Link>
            );
          })}
        </div>
      </>
    );
  }
  const p = preset && spec.preset ? spec.preset : null;
  const values = p ? p.values : {};
  return (
    <section className="panel step2" key={`${chosen.id}-${preset}`}>
      <div className="panel-head">
        <h3>Bước 2. Lịch cho {spec.name} · {text(chosen.id).slice(0, 8)}</h3>
        <Link href="/schedules#add">Đổi agent</Link>
      </div>
      {spec.preset ? (
        <nav aria-label="Mẫu có sẵn" className="chips">
          <Link href={`/schedules?agent=${chosen.id}&preset=1#add`} className="chip" aria-current={p ? "true" : undefined}>Gợi ý: {spec.preset.title}</Link>
          <Link href={`/schedules?agent=${chosen.id}#add`} className="chip" aria-current={p ? undefined : "true"}>Để trống</Link>
        </nav>
      ) : null}
      <form method="post" action="/actions/schedule-create" className="stack">
        <input type="hidden" name="agent_id" value={chosen.id} />
        <label className="field wide">Tên lịch
          <input name="title" required maxLength={200} defaultValue={p?.title || ""} placeholder="Ví dụ: Báo cáo Finance hằng ngày" />
        </label>
        <div className="field-grid">
          <label className="field">Chu kỳ
            <select name="cadence" defaultValue={p?.cadence || "daily"}>
              <option value="daily">Hằng ngày</option><option value="weekly">Hằng tuần</option><option value="monthly">Hằng tháng</option>
            </select>
          </label>
          <label className="field">Thứ (nếu hằng tuần)
            <select name="weekday" defaultValue={p?.weekday || "1"}>{WEEKDAYS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
          </label>
          <label className="field">Ngày (nếu hằng tháng)
            <input name="month_day" type="number" min={1} max={28} defaultValue={p?.month_day || "1"} /><small>Từ 1 đến 28</small>
          </label>
          <label className="field">Lúc
            <input name="time" type="time" required defaultValue={p?.time || "08:00"} />
          </label>
        </div>
        <div className="field-grid">
          {spec.fields.map((f) => <Field key={f.name} f={f} value={values[f.name]} formats={null} />)}
        </div>
        <div className="form-foot">
          <button type="submit">Thêm lịch</button>
          <span className="muted">Lịch chỉ tạo việc nội bộ, không gửi gì ra ngoài.</span>
        </div>
      </form>
    </section>
  );
}
