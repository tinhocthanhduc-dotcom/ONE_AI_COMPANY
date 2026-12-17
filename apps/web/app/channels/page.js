import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { webFormStatus } from "../lib/outbound.mjs";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";
import { vnDateTime } from "../lib/datetime.mjs";

export const dynamic = "force-dynamic";

// ONE-046/049 (ADR-0006 D3): where approved posts go: the organization's own WordPress and Facebook Page.
export default async function Channels({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const list = await load("/org/channels");
  const rows = list.status === 200 && Array.isArray(list.body) ? list.body : [];
  const wp = rows.find((r) => r?.channel === "wordpress");
  const fb = rows.find((r) => r?.channel === "facebook_page");
  const brevo = rows.find((r) => r?.channel === "brevo");
  const form = rows.find((r) => r?.channel === "web_form");
  const formStatus = form ? await load("/org/channels/web-form/status") : null;
  const owner = me.body?.role === "owner";
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Kênh đăng bài" intro="Nơi ONE đăng bài sau khi chủ duyệt: website, Facebook, email hàng loạt." />
      <Notice ok={ok} error={error} />
      {list.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {list.status !== 200 && list.status !== 403 ? <p role="alert">Không tải được (mã {list.status}).</p> : null}
      <section>
        <h2>Form web → Khách hỏi</h2>
        {form ? (
          <p>Đang đọc: <strong>{text(form.feed_url)}</strong> · khóa đã lưu (mã hóa, không hiển thị lại) · {webFormStatus(formStatus?.status === 200 ? formStatus.body : null)}</p>
        ) : <p>Chưa kết nối. Yêu cầu báo giá và đơn đặt trên web/landing chưa tự vào Khách hỏi.</p>}
        <p><small>Mỗi phút ONE đọc cổng của web (chỉ đọc, không ghi gì lên web). Mỗi yêu cầu mới có SĐT hoặc MST thành một Khách hỏi nguồn Website, mở Việc trả lời 5 phút giao nhân viên bán hàng.</small></p>
        {owner ? (
          <details className="connect" open={!form}>
            <summary>{form ? "Thay hoặc ngắt cổng" : "Kết nối form web"}</summary>
            <form method="post" action="/actions/channel-web-form" autoComplete="off">
              <p><label>Địa chỉ cổng (web tạo sẵn) <input name="feed_url" type="url" required maxLength={300} size={60} placeholder="https://tenmien.vn/wp-json/.../yeu-cau" defaultValue={form?.feed_url || ""} /></label></p>
              <p><label>Khóa của cổng <input name="key" type="password" required minLength={24} maxLength={200} /></label></p>
              <button type="submit">{form ? "Thay kết nối" : "Kết nối form web"}</button>
            </form>
            {form ? (
              <form method="post" action="/actions/channel-web-form-delete">
                <p><label>Gõ XOA để ngắt <input name="confirm" maxLength={10} /></label> <button type="submit">Ngắt cổng</button></p>
              </form>
            ) : null}
          </details>
        ) : null}
      </section>
      <section>
        <h2>WordPress</h2>
        {wp ? (
          <p>Đang kết nối: <strong>{text(wp.site_url)}</strong> · user <strong>{text(wp.username)}</strong> · mật khẩu ứng dụng đã lưu (mã hóa, không hiển thị lại) · cập nhật {vnDateTime(wp.updated_at) || text(wp.updated_at)}</p>
        ) : <p>Chưa kết nối.</p>}
        <p><small>Chỉ bài chủ (owner) đã duyệt mới được đăng. Kênh đăng thật trên máy chủ mặc định tắt (OUTBOUND_WORDPRESS_ENABLED); khi tắt, bài đã duyệt nằm chờ.</small></p>
        {owner ? (
          <details className="connect" open={!wp}>
            <summary>{wp ? "Thay hoặc xóa kết nối" : "Kết nối WordPress"}</summary>
            <ol>
              <li>Trong WordPress, tạo một user riêng cho ONE với vai trò <strong>Author</strong> (hoặc Editor). <strong>Không dùng Administrator</strong>: hệ thống sẽ từ chối đăng.</li>
              <li>Đăng nhập bằng user đó → Hồ sơ → Mật khẩu ứng dụng (Application Passwords) → đặt tên &ldquo;Office AI ONE&rdquo; → tạo, copy mật khẩu.</li>
              <li>Nhập địa chỉ site đúng dạng https cuối cùng (không bị chuyển hướng), ví dụ https://tenmien.vn.</li>
            </ol>
            <form method="post" action="/actions/channel-wordpress">
              <p><label>Địa chỉ site <input name="site_url" required maxLength={200} size={40} placeholder="https://tenmien.vn" defaultValue={wp?.site_url || ""} /></label></p>
              <p><label>User WordPress <input name="username" required maxLength={60} defaultValue={wp?.username || ""} /></label></p>
              <p><label>Mật khẩu ứng dụng <input name="app_password" type="password" required minLength={16} maxLength={200} autoComplete="off" /></label></p>
              <button type="submit">Lưu kết nối</button>
            </form>
            {wp ? (
              <form method="post" action="/actions/channel-wordpress-delete">
                <p><label>Gõ XOA để xóa kết nối <input name="confirm" maxLength={10} /></label> <button type="submit">Xóa kết nối</button></p>
              </form>
            ) : null}
          </details>
        ) : <p>Chỉ chủ (owner) thêm hoặc đổi kết nối.</p>}
      </section>
      <section>
        <h2>Facebook Page</h2>
        {fb ? (
          <p>Đang kết nối: Page <strong>{text(fb.page_name || fb.page_id)}</strong> (ID {text(fb.page_id)}) · token đã lưu (mã hóa, không hiển thị lại) · cập nhật {vnDateTime(fb.updated_at) || text(fb.updated_at)}</p>
        ) : <p>Chưa kết nối.</p>}
        <p><small>Chỉ bài chủ đã duyệt mới được đăng. Kênh mặc định tắt trên máy chủ (OUTBOUND_FACEBOOK_ENABLED). Gỡ bài trên Facebook = <strong>xóa</strong> bài (Facebook không có nháp), cũng cần chủ duyệt.</small></p>
        {owner ? (
          <details className="connect" open={!fb}>
            <summary>{fb ? "Thay hoặc xóa kết nối" : "Kết nối Facebook Page"}</summary>
            <ol>
              <li>Vào developers.facebook.com bằng tài khoản quản trị Page → Tạo ứng dụng (loại Doanh nghiệp) riêng cho cửa hàng, để ở chế độ phát triển (không cần Meta duyệt).</li>
              <li>Mở Graph API Explorer → chọn ứng dụng đó → xin quyền <strong>pages_show_list, pages_manage_posts, pages_read_engagement</strong> → lấy token người dùng, đổi sang token dài hạn, rồi lấy <strong>Page access token</strong> của Page (mục me/accounts).</li>
              <li>Dán Page ID và Page access token bên dưới. Hệ thống kiểm token đúng là token của Page trước mỗi lần đăng; token cá nhân sẽ bị từ chối.</li>
            </ol>
            <form method="post" action="/actions/channel-facebook" autoComplete="off">
              <p><label>Page ID <input name="page_id" required maxLength={25} pattern="[0-9]{5,25}" defaultValue={fb?.page_id || ""} /></label></p>
              <p><label>Tên Page (để nhận biết) <input name="page_name" maxLength={100} defaultValue={fb?.page_name || ""} /></label></p>
              <p><label>Page access token <input name="access_token" type="password" required minLength={40} maxLength={500} /></label></p>
              <button type="submit">Lưu kết nối</button>
            </form>
            {fb ? (
              <form method="post" action="/actions/channel-facebook-delete">
                <p><label>Gõ XOA để xóa kết nối <input name="confirm" maxLength={10} /></label> <button type="submit">Xóa kết nối</button></p>
              </form>
            ) : null}
          </details>
        ) : null}
      </section>
      <section>
        <h2>Email hàng loạt (Brevo)</h2>
        {brevo ? (
          <p>Đang kết nối: gửi từ <strong>{text(brevo.sender_name)}</strong> &lt;{text(brevo.sender_email)}&gt; · ĐT {text(brevo.phone)} · {text(brevo.address)}{brevo.website ? ` · ${text(brevo.website)}` : ""} · khóa API đã lưu (mã hóa, không hiển thị lại) · cập nhật {vnDateTime(brevo.updated_at) || text(brevo.updated_at)}</p>
        ) : <p>Chưa kết nối.</p>}
        <p><small>Chỉ thư chủ đã duyệt mới được gửi, chỉ tới người còn đồng ý trong Sổ đồng ý, tối đa 200 người/lần. Kênh mặc định tắt trên máy chủ (OUTBOUND_BREVO_ENABLED). Tên, điện thoại, email, địa chỉ, website dưới đây được in ở cuối mỗi thư theo Nghị định 91/2020.</small></p>
        {owner ? (
          <details className="connect" open={!brevo}>
            <summary>{brevo ? "Thay hoặc xóa kết nối" : "Kết nối Brevo"}</summary>
            <ol>
              <li>Tạo tài khoản Brevo của cửa hàng, xác minh tên miền gửi (SPF, DKIM, DMARC) và địa chỉ người gửi.</li>
              <li>Vào SMTP &amp; API → API keys → tạo khóa riêng cho ONE (bắt đầu bằng xkeysib-).</li>
            </ol>
            <form method="post" action="/actions/channel-brevo" autoComplete="off">
              <p><label>Email người gửi (đã xác minh trên Brevo) <input name="sender_email" type="email" required maxLength={254} defaultValue={brevo?.sender_email || ""} /></label></p>
              <p><label>Tên người gửi <input name="sender_name" required maxLength={100} defaultValue={brevo?.sender_name || ""} /></label></p>
              <p><label>Điện thoại <input name="phone" required maxLength={20} defaultValue={brevo?.phone || ""} /></label></p>
              <p><label>Địa chỉ <input name="address" required maxLength={200} size={60} defaultValue={brevo?.address || ""} /></label></p>
              <p><label>Website (không bắt buộc) <input name="website" type="url" maxLength={200} defaultValue={brevo?.website || ""} /></label></p>
              <p><label>Khóa API Brevo <input name="api_key" type="password" required minLength={28} maxLength={210} /></label></p>
              <button type="submit">Lưu kết nối</button>
            </form>
            {brevo ? (
              <form method="post" action="/actions/channel-brevo-delete">
                <p><label>Gõ XOA để xóa kết nối <input name="confirm" maxLength={10} /></label> <button type="submit">Xóa kết nối</button></p>
              </form>
            ) : null}
          </details>
        ) : null}
      </section>
    </main>
  );
}
