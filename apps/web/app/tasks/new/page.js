import { randomUUID } from "node:crypto";
import { Nav, Notice } from "../../lib/messages.js";
import { ROLE_LABELS, vnToday } from "../../lib/forms.mjs";
import { text } from "../../lib/report.mjs";
import { load } from "../../lib/session.js";

export const dynamic = "force-dynamic";

export default async function NewTask({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const agents = await load("/org/agents");
  const rows = agents.status === 200 && Array.isArray(agents.body) ? agents.body.filter((a) => a?.status === "active") : [];
  const today = vnToday();
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <h1>Giao task cho agent</h1>
      <Notice ok={ok} error={error} />
      {rows.length === 0 ? <p>Chưa có agent đang hoạt động. Vào trang Agent để tạo.</p> : null}
      <form method="post" action="/actions/task-create">
        <input type="hidden" name="key" value={randomUUID()} />
        <p><label>Agent <select name="agent_id" required>
          {rows.map((a) => <option key={a.id} value={text(a.id)}>{ROLE_LABELS[a.role_key] || text(a.role_key)} · {text(a.id).slice(0, 8)}</option>)}
        </select></label></p>
        <p><label>Tiêu đề <input name="title" required maxLength={500} size={60} /></label></p>
        <fieldset>
          <legend>Nội dung (điền theo loại agent)</legend>
          <p><label>Research: câu hỏi <input name="question" maxLength={500} size={60} /></label></p>
          <p><label>CEO: mục tiêu <input name="goal" maxLength={500} size={60} /></label></p>
          <p>Finance / Auditor: <label>từ ngày <input name="from" type="date" defaultValue={today} /></label>{" "}
            <label>đến ngày <input name="to" type="date" defaultValue={today} /></label> (câu hỏi Finance dùng ô Research ở trên, không bắt buộc)</p>
          <p>Sales / CSKH (để trống = mặc định): <label>tính đến ngày <input name="as_of" type="date" /></label>{" "}
            <label>báo trước <input name="lead_days" type="number" min={0} max={60} placeholder="7" /> ngày</label>{" "}
            <label>chu kỳ cho khách mới mua 1 lần <input name="default_cycle_days" type="number" min={7} max={730} /> ngày</label>{" "}
            <label>tối đa <input name="max_customers" type="number" min={1} max={15} placeholder="10" /> khách</label></p>
          <p><label>Sales: ưu đãi (chèn nguyên văn vào tin) <input name="offer" maxLength={200} size={50} /></label></p>
          <p><label>Sales: ghi chú cho agent <input name="note" maxLength={500} size={60} /></label></p>
          <p><small>Agent Sales chỉ soạn bản nháp tin nhắc và báo giá; không gửi gì cho khách. Anh/chị xem và tự gửi.</small></p>
        </fieldset>
        <button type="submit">Giao và chạy</button>
      </form>
      <p><small>Task tạo xong được đưa vào hàng đợi; worker chạy trong vài giây nếu đang bật model giả.</small></p>
    </main>
  );
}
