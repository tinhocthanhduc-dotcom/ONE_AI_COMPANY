import Link from "next/link";

const ERRORS = {
  input: "Dữ liệu nhập chưa hợp lệ.",
  forbidden: "Vai trò của anh/chị không có quyền thao tác này.",
  notfound: "Không tìm thấy dữ liệu.",
  conflict: "Thao tác xung đột với trạng thái hiện tại (đã làm rồi, hết hạn, hoặc thiếu điều kiện).",
  session: "Phiên đăng nhập đã hết.",
  api: "API không phản hồi đúng, thử lại sau.",
};

export function Notice({ ok, error }) {
  if (typeof error === "string") return <p role="alert">{ERRORS[error] || ERRORS.api}</p>;
  if (typeof ok === "string") return <p role="status">Đã lưu.</p>;
  return null;
}

export function Nav({ role }) {
  return (
    <nav>
      <Link href="/tasks">Task</Link> · <Link href="/tasks/new">Giao task</Link> · <Link href="/approvals">Chờ duyệt</Link> · <Link href="/agents">Agent</Link> · <Link href="/profile">Hồ sơ</Link>
      {role === "admin" || role === "owner" ? <> · <Link href="/costs">Chi phí</Link></> : null}
      {role === "owner" ? <> · <Link href="/setup">Thiết lập</Link></> : null}
      <form method="post" action="/auth/logout" style={{ display: "inline", marginLeft: "1em" }}><button type="submit">Đăng xuất</button></form>
    </nav>
  );
}
