import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { ItemRows } from "../lib/requestviews.js";
import { STAGES, progress, vnDay } from "../lib/requests.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-186 (CC2): the owner states a goal, a result and a deadline; each line becomes a Việc for a department.
export default async function Requests({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const data = await load("/org/requests");
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : {};
  const rows = Array.isArray(body.requests) ? body.requests.filter((r) => isUuid(r?.id)) : [];
  const departments = Array.isArray(body.departments) ? body.departments.filter((d) => typeof d?.key === "string") : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Yêu cầu giao phòng ban" intro="Anh/chị nêu mục tiêu, kết quả mong muốn và hạn; mỗi dòng thành một Việc cho phòng ban. Xong hết thì anh/chị nghiệm thu hoặc giao lại." />
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {data.status === 200 ? (
        <>
          {rows.length === 0 ? <p className="empty">Chưa có yêu cầu nào.</p> : (
            <table>
              <thead><tr><th>Yêu cầu</th><th>Hạn</th><th>Tiến độ</th><th>Trạng thái</th></tr></thead>
              <tbody>
                {rows.map((r) => {
                  const p = progress(r);
                  return (
                    <tr key={r.id}>
                      <td><Link href={`/requests/${r.id}`}>{text(r.title)}</Link>{Number.isInteger(r.rounds) && r.rounds > 1 ? <small> (vòng {r.rounds})</small> : null}</td>
                      <td>{vnDay(r.due_on)}</td>
                      <td>{p.line}{p.percent !== null ? <span className="meter" aria-hidden="true"><span style={{ width: `${p.percent}%` }} className={p.overdue ? "meter-bar warn" : "meter-bar"} /></span> : null}</td>
                      <td>{r.stage === "review" ? <strong>{STAGES.review}</strong> : STAGES[r.stage] || "—"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          <section>
            <h2>Gửi yêu cầu mới</h2>
            <form method="post" action="/actions/requests">
              <input type="hidden" name="op" value="create" />
              <p><label>Yêu cầu <input name="title" required maxLength={200} size={60} placeholder="Ví dụ: Tăng doanh thu dịch vụ máy in tháng tới" /></label></p>
              <p><label>Kết quả mong muốn<br /><textarea name="result" maxLength={2000} rows={3} cols={70} /></label></p>
              <p><label>Hạn hoàn thành <input type="date" name="due_on" required /></label></p>
              <p><label><input type="checkbox" name="ceo_plan" /> Để agent CEO đề xuất cách chia việc (tốn phí model)</label></p>
              <ItemRows departments={departments} briefApp={body.brief_app === true} required={false} />
              <p><small>Mỗi dòng có chữ thành một Việc «Việc giao tay» của phòng đó, giao người ít việc nhất của phòng (chưa có ai thì để trống); hạn 17:00 ngày hạn. Nhờ agent CEO thì có thể để trống các dòng: đề xuất hiện ở trang yêu cầu, anh/chị sửa rồi mới tạo Việc. Email và số điện thoại được che trước khi lưu.</small></p>
              <button type="submit">Gửi yêu cầu</button>
            </form>
          </section>
        </>
      ) : null}
    </main>
  );
}
