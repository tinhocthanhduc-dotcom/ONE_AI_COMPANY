import Link from "next/link";

const ERRORS = {
  input: "Dữ liệu nhập chưa hợp lệ.",
  forbidden: "Vai trò của anh/chị không có quyền thao tác này.",
  notfound: "Không tìm thấy dữ liệu.",
  conflict: "Thao tác xung đột với trạng thái hiện tại (đã làm rồi, hết hạn, hoặc thiếu điều kiện).",
  session: "Phiên đăng nhập đã hết.",
  api: "API không phản hồi đúng, thử lại sau.",
  file: "File không nhận được: cần file Excel (.xlsx) hoặc CSV UTF-8, tối đa 5 MB, không có macro.",
  toomany: "Đã quá 6 lần đồng bộ/tải lên trong 1 giờ cho nguồn này, thử lại sau.",
  confirm: "Gõ XOA để xác nhận xóa nguồn.",
};

const OKS = {
  uploaded: "Đã nhận file, đang chờ đồng bộ. Tải lại trang sau ít phút để xem kết quả.",
  queued: "Đã xếp lịch đồng bộ.",
  deleted: "Đã xóa nguồn. File tải lên bị xóa ngay; dữ liệu đã đồng bộ được xóa sau 30 ngày.",
  prepared: "Đã tạo yêu cầu gửi email. Chưa gửi gì: chủ (owner) xem và duyệt bên dưới.",
  reconciled: "Đã ghi kết quả đối soát.",
  wp_prepared: "Đã tạo yêu cầu đăng WordPress. Chưa đăng gì: chủ (owner) xem và duyệt bên dưới.",
  wp_connected: "Đã lưu kết nối WordPress (mật khẩu ứng dụng đã mã hóa, không hiển thị lại).",
  wp_deleted: "Đã xóa kết nối WordPress.",
  plan_created: "Đã lập lịch nội dung tháng. Chưa đăng gì: soạn bài từ báo cáo Marketing rồi chọn mục lịch.",
  plan_changed: "Đã lưu mục lịch.",
  fb_prepared: "Đã tạo yêu cầu đăng Facebook. Chưa đăng gì: chủ (owner) xem và duyệt bên dưới.",
  messenger_prepared: "Đã tạo yêu cầu trả lời Messenger. Chưa gửi gì: chủ (owner) duyệt bên dưới trước khi hết 24 giờ.",
  fb_connected: "Đã lưu kết nối Facebook Page (token đã mã hóa, không hiển thị lại).",
  fb_deleted: "Đã xóa kết nối Facebook Page.",
  bulk_prepared: "Đã tạo yêu cầu gửi email hàng loạt. Chưa gửi gì: chủ (owner) xem danh sách và duyệt bên dưới.",
  brevo_connected: "Đã lưu kết nối Brevo (khóa API đã mã hóa, không hiển thị lại).",
  brevo_deleted: "Đã xóa kết nối Brevo.",
  lead_added: "Đã thêm khách tiềm năng.",
  lead_stage: "Đã cập nhật giai đoạn.",
  lead_follow_up: "Đã lưu lịch liên hệ lại.",
  lead_consent: "Đã ghi đồng ý nhận tin vào sổ đồng ý.",
  lead_erased: "Đã xóa dữ liệu cá nhân của khách tiềm năng.",
  einvoice_buyer: "Đã lưu thông tin người mua.",
  einvoice_ref: "Đã ghi số hóa đơn điện tử.",
  support_ticket_added: "Đã ghi tin khách (email/SĐT trong tin đã được che).",
  support_answered: "Đã ghi đã trả lời khách.",
  support_closed: "Đã đóng tin.",
  support_template_added: "Đã duyệt câu trả lời mẫu. Agent Customer Care có thể trích nguyên văn.",
  support_template_retired: "Đã ngừng câu trả lời mẫu.",
  consent_added: "Đã ghi người đồng ý nhận tin (địa chỉ đã mã hóa).",
  consent_imported: "Đã nhập danh sách. Dòng trùng hoặc sai định dạng bị bỏ qua; xem số lượng ở bảng bên dưới.",
  consent_withdrawn: "Đã ghi rút đồng ý. Người này sẽ không bao giờ nằm trong lô gửi.",
  consent_erased: "Đã xóa địa chỉ và tên; chỉ giữ dấu để không liên hệ lại.",
  case_created: "Đã tạo Việc.",
  case_moved: "Đã chuyển bước.",
  case_noted: "Đã ghi chú.",
  case_assigned: "Đã giao lại.",
  case_cancelled: "Đã hủy Việc.",
  withdraw_requested: "Đã tạo yêu cầu gỡ bài (chuyển về nháp). Chủ (owner) duyệt ở trang Chờ duyệt.",
};

export function Notice({ ok, error }) {
  if (typeof error === "string") return <p role="alert">{ERRORS[error] || ERRORS.api}</p>;
  if (typeof ok === "string") return <p role="status">{OKS[ok] || "Đã lưu."}</p>;
  return null;
}

export function Nav({ role, ledger = false }) {
  return (
    <nav>
      <Link href="/tasks">Task</Link> · <Link href="/tasks/new">Giao task</Link> · <Link href="/approvals">Chờ duyệt</Link> · <Link href="/agents">Agent</Link> · <Link href="/profile">Hồ sơ</Link>
      {role === "admin" || role === "owner" ? <> · <Link href="/costs">Chi phí</Link> · <Link href="/metrics">Số liệu</Link> · <Link href="/board">Bảng tuần</Link> · <Link href="/cases">Việc</Link> · <Link href="/sources">Nguồn dữ liệu</Link> · <Link href="/schedules">Lịch chạy</Link> · <Link href="/outbound">Gửi đi</Link> · <Link href="/channels">Kênh đăng</Link> · <Link href="/content-plan">Lịch nội dung</Link> · <Link href="/consents">Sổ đồng ý</Link> · <Link href="/support">CSKH</Link>{ledger ? <> · <Link href="/ledger">Sổ cái ONE</Link> · <Link href="/one-leads">Khách tiềm năng ONE</Link> · <Link href="/einvoice">Hóa đơn điện tử</Link></> : null}</> : null}
      {role === "owner" ? <> · <Link href="/setup">Thiết lập</Link></> : null}
      <form method="post" action="/auth/logout" style={{ display: "inline", marginLeft: "1em" }}><button type="submit">Đăng xuất</button></form>
    </nav>
  );
}
