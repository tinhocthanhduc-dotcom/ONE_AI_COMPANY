import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { PASSWORD_MAX, PASSWORD_MIN } from "../lib/account.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-175: every signed-in person (owner, staff, any role) changes their own password here.
export default async function Account({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Đổi mật khẩu" intro="Đổi mật khẩu đăng nhập của chính anh/chị. Sau khi đổi, mọi phiên đăng nhập khác (máy khác, điện thoại) bị đăng xuất; phiên này giữ nguyên." />
      <Notice ok={ok} error={error} />
      <form method="post" action="/actions/password-change" autoComplete="on">
        <p><label>Mật khẩu hiện tại<br />
          <input type="password" name="current_password" required maxLength={PASSWORD_MAX} autoComplete="current-password" />
        </label></p>
        <p><label>Mật khẩu mới (từ {PASSWORD_MIN} ký tự)<br />
          <input type="password" name="new_password" required minLength={PASSWORD_MIN} maxLength={PASSWORD_MAX} autoComplete="new-password" />
        </label></p>
        <p><label>Nhập lại mật khẩu mới<br />
          <input type="password" name="new_password_again" required minLength={PASSWORD_MIN} maxLength={PASSWORD_MAX} autoComplete="new-password" />
        </label></p>
        <button type="submit">Đổi mật khẩu</button>
      </form>
      <p><small>Quên mật khẩu: nhờ chủ doanh nghiệp đặt lại ở trang Nhân viên; chủ doanh nghiệp quên thì liên hệ nhà cung cấp ONE.</small></p>
    </main>
  );
}
