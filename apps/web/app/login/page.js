import { BRAND_NAME } from "../lib/brand.mjs";

export const dynamic = "force-dynamic";

export default async function Login({ searchParams }) {
  const { error } = await searchParams;
  return (
    <main className="login">
      <h1>Đăng nhập {BRAND_NAME}</h1>
      {error ? <p role="alert">Sai email hoặc mật khẩu, hoặc API không phản hồi.</p> : null}
      <form method="post" action="/auth/login">
        <p><label>Email <input name="email" type="email" autoComplete="username" required maxLength={320} /></label></p>
        <p><label>Mật khẩu <input name="password" type="password" autoComplete="current-password" required maxLength={1024} /></label></p>
        <button type="submit">Đăng nhập</button>
      </form>
    </main>
  );
}
