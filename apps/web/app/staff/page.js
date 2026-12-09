import { isUuid } from "../lib/api.mjs";
import { vnd } from "../lib/goals.mjs";
import { vnToday } from "../lib/forms.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

const ROLE = { owner: "Chủ", admin: "Quản lý", operator: "Nhân viên" };

// ONE-081 (ADR-0007 D7): members who take cases, their department, skills and load. Admin edits profiles;
// staff KPIs (personal data of employees) are shown to the owner only.
export default async function Staff({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const owner = me.body?.role === "owner";
  const data = await load("/org/staff");
  const month = vnToday().slice(0, 7);
  const kpi = owner ? await load(`/org/staff/kpi/${month}`) : null;
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : {};
  const people = Array.isArray(body.staff) ? body.staff.filter((p) => isUuid(p?.user_id)) : [];
  const departments = Array.isArray(body.departments) ? body.departments.filter((d) => typeof d?.key === "string") : [];
  const rows = kpi?.status === 200 && Array.isArray(kpi.body?.staff) ? kpi.body.staff.filter((r) => isUuid(r?.user_id)) : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <h1>Nhân viên</h1>
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {data.status === 200 ? (
        <>
          <p><small>Gắn phòng và kỹ năng cho từng người để giao Việc «tự chọn theo phòng»: hệ thống chọn người của phòng đang ít việc nhất, chưa vượt sức chứa. Tạo tài khoản nhân viên mới bằng lệnh trên máy chủ (xem docs/ONBOARDING.md), không tạo qua web.</small></p>
          {people.length === 0 ? <p className="empty">Chưa có thành viên nào nhận việc được.</p> : (
            <table>
              <thead><tr><th>Người</th><th>Phòng · kỹ năng · sức chứa</th><th className="num">Việc mở</th><th className="num">Quá hạn</th></tr></thead>
              <tbody>
                {people.map((p) => (
                  <tr key={p.user_id}>
                    <td>{text(p.name)}<br /><small>{ROLE[p.role] || text(p.role)}{p.active ? "" : " · đã ngưng"}</small></td>
                    <td>
                      <form method="post" action="/actions/staff">
                        <input type="hidden" name="user_id" value={p.user_id} />
                        <select name="department" defaultValue={p.department || ""} required aria-label={`Phòng của ${text(p.name)}`}>
                          <option value="" disabled>Chọn phòng</option>
                          {departments.map((d) => <option key={d.key} value={d.key}>{text(d.name)}</option>)}
                        </select>{" "}
                        <input name="skills" defaultValue={(p.skills || []).map(text).join(", ")} size={24} placeholder="Kỹ năng, cách nhau dấu phẩy" aria-label="Kỹ năng" />{" "}
                        <input name="capacity" type="number" min={1} max={100} defaultValue={Number(p.capacity) || 10} style={{ width: "5em" }} aria-label="Số việc mở tối đa" />{" "}
                        <button type="submit" className="btn-quiet">Lưu</button>
                      </form>
                    </td>
                    <td className="num">{Number(p.open_cases) || 0}</td>
                    <td className="num">{Number(p.overdue_cases) || 0}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {owner ? (
            <>
              <h2>KPI nhân viên tháng {month.slice(5)}/{month.slice(0, 4)} <small>(chỉ chủ xem)</small></h2>
              {kpi?.status !== 200 ? <p role="alert">Không tải được KPI (mã {kpi?.status}).</p> : (
                <table>
                  <thead><tr><th>Người</th><th className="num">Bước đã xong</th><th className="num">Đúng hạn</th><th className="num">Trả lại</th><th className="num">Tiền đã thu</th></tr></thead>
                  <tbody>
                    {rows.map((r) => (
                      <tr key={r.user_id}>
                        <td>{text(r.name)}</td>
                        <td className="num">{Number(r.finished) || 0}</td>
                        <td className="num">{Number.isInteger(r.on_time_percent) ? `${r.on_time_percent}%` : "—"}</td>
                        <td className="num">{Number(r.declined) || 0}</td>
                        <td className="num">{vnd(r.collected_minor)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              <p><small>Số liệu tính từ dòng thời gian của Việc. Agent không đánh giá, khen hay phạt nhân viên; đó là việc của chủ.</small></p>
            </>
          ) : null}
        </>
      ) : null}
    </main>
  );
}
