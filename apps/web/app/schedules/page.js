import { Nav, Notice } from "../lib/messages.js";
import { MARKETING_FORMATS, ROLE_LABELS, STRATEGY_HORIZONS } from "../lib/forms.mjs";
import { text } from "../lib/report.mjs";
import { OUTCOMES, PERIOD_LABELS, PERIODS, WEEKDAYS } from "../lib/schedule.mjs";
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
  const { ok, error } = await searchParams;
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
      <Nav role={role} ledger={me.body?.ledger === true} />
      <h1>Lịch chạy agent</h1>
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
          <table>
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
                    <form method="post" action="/actions/schedule-status" style={{ display: "inline" }}>
                      <input type="hidden" name="schedule_id" value={text(s.id)} />
                      <input type="hidden" name="status" value={s.status === "active" ? "paused" : "active"} />
                      <button type="submit">{s.status === "active" ? "Tạm dừng" : "Bật lại"}</button>
                    </form>{" "}
                    <form method="post" action="/actions/schedule-status" style={{ display: "inline" }}>
                      <input type="hidden" name="schedule_id" value={text(s.id)} />
                      <input type="hidden" name="status" value="deleted" />
                      <button type="submit">Xóa</button>
                    </form>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>

          <h2>Thêm lịch cho agent</h2>
          <form method="post" action="/actions/schedule-create">
            <p><label>Agent <select name="agent_id" required>
              {active.map((a) => <option key={text(a.id)} value={text(a.id)}>{ROLE_LABELS[a.role_key] || text(a.role_key)} · {text(a.id).slice(0, 8)}</option>)}
            </select></label>{" "}
            <label>Tên lịch <input name="title" required maxLength={200} size={40} placeholder="Báo cáo Finance hằng ngày" /></label></p>
            <p><label>Chu kỳ <select name="cadence" defaultValue="daily">
              <option value="daily">Hằng ngày</option><option value="weekly">Hằng tuần</option><option value="monthly">Hằng tháng</option>
            </select></label>{" "}
            <label>vào <select name="weekday" defaultValue="1">{WEEKDAYS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label> (hằng tuần){" "}
            <label>ngày <input name="month_day" type="number" min={1} max={28} defaultValue={1} /></label> (hằng tháng, 1–28){" "}
            <label>lúc <input name="time" type="time" required defaultValue="08:00" /></label></p>
            <p>Finance / Auditor: <label>kỳ dữ liệu <select name="period" defaultValue="yesterday">
              {PERIODS.map((p) => <option key={p} value={p}>{PERIOD_LABELS[p]}</option>)}
            </select></label>{" "}
            <label>câu hỏi (không bắt buộc) <input name="question" maxLength={500} size={40} /></label></p>
            <p>Research: dùng ô câu hỏi ở trên (bắt buộc). <label>CEO: mục tiêu <input name="goal" maxLength={500} size={40} /></label></p>
            <p>Sales / CSKH (để trống = mặc định): <label>báo trước <input name="lead_days" type="number" min={0} max={60} placeholder="7" /> ngày</label>{" "}
              <label>chu kỳ khách mua 1 lần <input name="default_cycle_days" type="number" min={7} max={730} /> ngày</label>{" "}
              <label>tối đa <input name="max_customers" type="number" min={1} max={15} placeholder="10" /> khách</label>{" "}
              <label>ưu đãi <input name="offer" maxLength={200} size={30} /></label></p>
            <p>Marketing: <label>chủ đề <input name="topic" maxLength={300} size={30} /></label>{" "}
              {Object.entries(MARKETING_FORMATS).map(([value, label]) => (
                <label key={value}><input type="checkbox" name="formats" value={value} defaultChecked /> {label}</label>))}{" "}
              <label>tối đa <input name="max_drafts" type="number" min={1} max={5} placeholder="2" /> bài</label>{" "}
              <label>từ khóa (dấu phẩy) <input name="keywords" maxLength={700} size={30} /></label></p>
            <p>Operations / kho (để trống = mặc định): <label>xét bán trong <input name="sales_days" type="number" min={7} max={365} placeholder="30" /> ngày</label>{" "}
              <label>sắp hết khi đủ bán dưới <input name="cover_days" type="number" min={1} max={180} placeholder="14" /> ngày</label>{" "}
              <label>gợi ý nhập đủ <input name="target_days" type="number" min={1} max={365} placeholder="30" /> ngày</label>{" "}
              <label>chậm bán khi không bán <input name="slow_days" type="number" min={14} max={730} placeholder="90" /> ngày</label></p>
            <p><label>Sales / Marketing / Operations / Customer Care: ghi chú cho agent <input name="note" maxLength={500} size={40} /></label></p>
            <p>Strategy: <label>mục tiêu cho <select name="horizon" defaultValue="month">
              {Object.entries(STRATEGY_HORIZONS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>{" "}
              <label>dựa trên <input name="lookback_months" type="number" min={1} max={12} placeholder="3" /> tháng</label>{" "}
              <label>tối đa <input name="max_goals" type="number" min={1} max={5} placeholder="3" /> mục tiêu</label></p>
            <p>Customer Care: <label>số tin tối đa <input name="max_tickets" type="number" min={1} max={30} placeholder="15" /></label> <label>số đánh giá Google tối đa <input name="max_reviews" type="number" min={0} max={30} placeholder="10" /></label> <label>số hội thoại Messenger tối đa <input name="max_chats" type="number" min={0} max={30} placeholder="15" /></label></p>
            <p>Product / Engineering: <label>xem lại <input name="review_days" type="number" min={7} max={365} placeholder="90 / 30" /> ngày</label>{" "}
              <label>tối đa <input name="max_ideas" type="number" min={1} max={10} placeholder="5" /> đề xuất</label>{" "}
              <label>trọng tâm <input name="focus" maxLength={500} size={30} /></label></p>
            <button type="submit">Thêm lịch</button>
          </form>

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
