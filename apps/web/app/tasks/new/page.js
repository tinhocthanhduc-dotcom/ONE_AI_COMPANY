import { randomUUID } from "node:crypto";
import { Nav, Notice } from "../../lib/messages.js";
import { MARKETING_FORMATS, ROLE_LABELS, STRATEGY_HORIZONS, vnToday } from "../../lib/forms.mjs";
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
          <p>Marketing: <label>chủ đề <input name="topic" maxLength={300} size={50} /></label>{" "}
            {Object.entries(MARKETING_FORMATS).map(([value, label]) => (
              <label key={value}><input type="checkbox" name="formats" value={value} defaultChecked /> {label}</label>))}{" "}
            <label>tối đa <input name="max_drafts" type="number" min={1} max={5} placeholder="2" /> bài</label></p>
          <p><label>Marketing: từ khóa SEO (cách nhau dấu phẩy, tối đa 10) <input name="keywords" maxLength={700} size={50} /></label>{" "}
            <label>dựa vào sản phẩm bán chạy (chỉ khi người giao là admin/chủ) <select name="use_top_products" defaultValue="yes">
              <option value="yes">Có</option><option value="no">Không</option></select></label></p>
          <p>Operations / kho (để trống = mặc định; dùng chung ô &quot;tính đến ngày&quot; ở trên): <label>xét bán trong <input name="sales_days" type="number" min={7} max={365} placeholder="30" /> ngày</label>{" "}
            <label>báo sắp hết khi đủ bán dưới <input name="cover_days" type="number" min={1} max={180} placeholder="14" /> ngày</label>{" "}
            <label>gợi ý nhập đủ <input name="target_days" type="number" min={1} max={365} placeholder="30" /> ngày</label>{" "}
            <label>chậm bán khi không bán <input name="slow_days" type="number" min={14} max={730} placeholder="90" /> ngày</label>{" "}
            <label>tối đa <input name="max_items" type="number" min={1} max={30} placeholder="20" /> mục</label></p>
          <p><label>Sales / Marketing / Operations / Customer Care: ghi chú cho agent <input name="note" maxLength={500} size={60} /></label></p>
          <p>Strategy (dùng chung ô &quot;tính đến ngày&quot;): <label>mục tiêu cho <select name="horizon" defaultValue="month">
            {Object.entries(STRATEGY_HORIZONS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>{" "}
            <label>dựa trên <input name="lookback_months" type="number" min={1} max={12} placeholder="3" /> tháng gần nhất</label>{" "}
            <label>tối đa <input name="max_goals" type="number" min={1} max={5} placeholder="3" /> mục tiêu</label></p>
          <p>Product / Engineering: <label>xem lại <input name="review_days" type="number" min={7} max={365} placeholder="90 / 30" /> ngày (Product từ 30)</label>{" "}
            <label>tối đa <input name="max_ideas" type="number" min={1} max={10} placeholder="5" /> đề xuất</label></p>
          <p><label>Strategy / Product / Engineering: trọng tâm <input name="focus" maxLength={500} size={60} /></label></p>
          <p>Customer Care: <label>số tin tối đa <input name="max_tickets" type="number" min={1} max={30} placeholder="15" /></label> <label>số đánh giá Google tối đa <input name="max_reviews" type="number" min={0} max={30} placeholder="10" /></label> <label>số hội thoại Messenger tối đa <input name="max_chats" type="number" min={0} max={30} placeholder="15" /></label></p>
          <p><small>Sales chỉ soạn bản nháp tin nhắc và báo giá; Marketing chỉ soạn bản nháp bài viết; Operations chỉ cảnh báo kho; Strategy, Product, Engineering chỉ đề xuất (Engineering không sửa code, không deploy). Không agent nào gửi, đăng hay đặt hàng; anh/chị xem rồi tự làm.</small></p>
        </fieldset>
        <button type="submit">Giao và chạy</button>
      </form>
      <p><small>Task tạo xong được đưa vào hàng đợi; worker chạy trong vài giây nếu đang bật model giả.</small></p>
    </main>
  );
}
