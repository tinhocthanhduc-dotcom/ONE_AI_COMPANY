import Link from "next/link";
import { BRAND_NAME } from "./brand.mjs";
import { cookies } from "next/headers";
import { MENU_COOKIE, canShorten, foldUnused, navGroups, shortGroups, withoutPlanPages } from "./nav.mjs";
import { load } from "./session.js";
import { FlowBar } from "./FlowBar.js";
import { NavLinks } from "./NavLinks.js";
import { TableCards } from "./TableCards.js";

const ERRORS = {
  input: "Dữ liệu nhập chưa hợp lệ.",
  wording: "Chưa đổi mẫu: câu mới phải giữ [tên khách], [số tiền], [link đánh giá] nếu câu cũ có, và không ghi tay số tiền, ngày, số điện thoại, email hay link.",
  plan: "Gói đang dùng đã hết chỗ cho mục này. Xem mức đã dùng ở Chi phí AI; muốn thêm thì liên hệ ONE để nâng gói.",
  start_source: "Loại dữ liệu này đã có nguồn khác, thêm nữa thì đơn bị tính hai lần. Muốn đổi thì xóa nguồn cũ ở Nguồn dữ liệu trước.",
  start_key: "Tên cửa hàng hoặc khóa chưa đúng dạng. Chép lại đúng như phần mềm hiện.",
  start_secret: "Máy chủ chưa bật nơi cất khóa kết nối, báo người quản trị ONE.",
  morning_pick: "Chưa chọn mục nào.",
  plan_pick: "Chưa có dòng nào giao được. Chọn ít nhất một dòng chưa qua ngày, hoặc bấm Không duyệt cả bản.",
  plan_closed: "Kế hoạch này đã được trả lời hoặc đã quá hạn duyệt.",
  forbidden: "Vai trò của anh/chị không có quyền thao tác này.",
  notfound: "Không tìm thấy dữ liệu.",
  conflict: "Thao tác xung đột với trạng thái hiện tại (số liệu đã đổi hoặc quá cũ, đã làm rồi, hết hạn, thiếu điều kiện, hoặc kênh này do app phòng ban giữ).",
  session: "Phiên đăng nhập đã hết.",
  api: "API không phản hồi đúng, thử lại sau.",
  file: "File không nhận được: cần file Excel (.xlsx) hoặc CSV UTF-8, tối đa 5 MB, không có macro.",
  toomany: "Đã quá 6 lần đồng bộ/tải lên trong 1 giờ cho nguồn này, thử lại sau.",
  confirm: "Gõ XOA để xác nhận xóa nguồn.",
  staff_password: "Mật khẩu cần từ 12 ký tự và hai lần nhập phải giống nhau.",
  staff_email: "Email này đã có tài khoản trong ONE. Dùng email khác.",
  staff_shared: "Người này còn thuộc tổ chức khác nên không đặt lại mật khẩu từ đây được.",
  staff_seller_taken: "Mã người bán này đã gắn cho người khác.",
  stock_item: "Chưa lưu: SKU không được trống; số tồn ≥ 0; giá vốn, giá bán là số đồng nguyên.",
  stock_item_input: "Chưa lưu: số tồn đang âm (đã bán nhiều hơn số kiểm). Nhập số tồn thật cùng giá vốn.",
  stock_lines: "Danh sách hàng chưa hợp lệ: mỗi dòng gồm SKU, số lượng (kiểm kho ≥ 0, nhập > 0, điều chỉnh khác 0), giá vốn là số đồng nguyên; không trùng SKU; tối đa 500 dòng.",
  password_new: "Mật khẩu mới cần từ 12 ký tự, khác mật khẩu hiện tại, và hai lần nhập phải giống nhau.",
  password_wrong: "Mật khẩu hiện tại không đúng.",
  password_toomany: "Đã thử đổi mật khẩu quá 5 lần trong 1 giờ, thử lại sau.",
  staff_toomany: "Đã quá 30 lần thêm, khóa hoặc đặt mật khẩu tài khoản trong 1 giờ, thử lại sau.",
};

const OKS = {
  uploaded: "Đã nhận file, đang chờ đồng bộ. Tải lại trang sau ít phút để xem kết quả.",
  queued: "Đã xếp lịch đồng bộ.",
  app_key: "Đã gắn khóa mới cho mọi nguồn của app và xếp lịch đồng bộ. Tải lại trang sau 1–2 phút: nguồn nào còn báo bị từ chối khóa nghĩa là khóa vừa dán chưa đúng.",
  app_key_partial: "Đã gắn khóa mới cho mọi nguồn của app. Vài nguồn chưa đồng bộ ngay được (đang chạy dở, tạm dừng hoặc đã quá 6 lần trong 1 giờ); nguồn không tạm dừng sẽ tự đọc lại theo lịch.",
  password_changed: "Đã đổi mật khẩu. Các phiên đăng nhập khác của anh/chị (máy khác, trình duyệt khác) đã bị đăng xuất.",
  recipient_erased: "Đã xóa thông tin người nhận của đơn này.",
  stock_item: "Đã lưu.",
  stock_item_same: "Không có gì thay đổi.",
  stock_count: "Đã ghi kiểm kho. Số tồn tính lại từ ngày kiểm.",
  stock_receive: "Đã ghi phiếu nhập hàng.",
  stock_adjust: "Đã ghi điều chỉnh kho.",
  deleted: "Đã xóa nguồn. File tải lên bị xóa ngay; dữ liệu đã đồng bộ được xóa sau 30 ngày.",
  prepared: "Đã tạo yêu cầu gửi email. Chưa gửi gì: chủ (owner) xem và duyệt bên dưới.",
  reconciled: "Đã ghi kết quả đối soát.",
  wp_prepared: "Đã tạo yêu cầu đăng WordPress. Chưa đăng gì: chủ (owner) xem và duyệt bên dưới.",
  wp_connected: "Đã lưu kết nối WordPress (mật khẩu ứng dụng đã mã hóa, không hiển thị lại).",
  wp_deleted: "Đã xóa kết nối WordPress.",
  plan_pace: "Đã lưu số bài mỗi tuần. App Marketing nhận thay đổi ở lượt đồng bộ tới (mỗi giờ).",
  plan_pace_kept: "Đã lưu số bài mỗi tuần, nhưng tháng này còn nhiều hơn số anh chọn vì ONE giữ lại bài đã đăng, bài đang chờ duyệt hoặc đã duyệt ở ONE, bài broadcast, bài anh đã sửa và video app đang làm. Số hiện bên dưới là số thực còn lại; các tháng sau theo số anh vừa chọn.",
  plan_videos: "Đã thay các video trùng sản phẩm. App Marketing bỏ mục cũ và nhận mục mới ở lượt đồng bộ tới (mỗi giờ).",
  plan_videos_same: "Không có video nào cần thay: các video cùng sản phẩm đã cách nhau đủ xa, hoặc chưa có sản phẩm nào hợp hơn.",
  plan_pace_same: "Số bài không đổi, không có gì để lưu.",
  plan_created: "Đã lập lịch nội dung tháng. Chưa đăng gì: soạn bài từ báo cáo Marketing rồi chọn mục lịch.",
  plan_changed: "Đã lưu mục lịch.",
  fb_prepared: "Đã tạo yêu cầu đăng Facebook. Chưa đăng gì: chủ (owner) xem và duyệt bên dưới.",
  messenger_prepared: "Đã tạo yêu cầu trả lời Messenger. Chưa gửi gì: chủ (owner) duyệt bên dưới trước khi hết 24 giờ.",
  fb_connected: "Đã lưu kết nối Facebook Page (token đã mã hóa, không hiển thị lại).",
  fb_deleted: "Đã xóa kết nối Facebook Page.",
  bulk_prepared: "Đã tạo yêu cầu gửi email hàng loạt. Chưa gửi gì: chủ (owner) xem danh sách và duyệt bên dưới.",
  brevo_connected: "Đã lưu kết nối Brevo (khóa API đã mã hóa, không hiển thị lại).",
  brevo_deleted: "Đã xóa kết nối Brevo.",
  web_form_connected: "Đã lưu cổng form web (khóa đã mã hóa, không hiển thị lại). Yêu cầu mới sẽ vào Khách hỏi trong khoảng 1 phút.",
  web_form_deleted: "Đã ngắt cổng form web.",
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
  review_reply_queued: "Đã duyệt câu trả lời. App Marketing sẽ đăng lên Google trong vài phút.",
  review_reply_cancelled: "Đã lấy lại câu trả lời, app chưa đăng.",
  consent_added: "Đã ghi người đồng ý nhận tin (địa chỉ đã mã hóa).",
  consent_imported: "Đã nhập danh sách. Dòng trùng hoặc sai định dạng bị bỏ qua; xem số lượng ở bảng bên dưới.",
  consent_withdrawn: "Đã ghi rút đồng ý. Người này sẽ không bao giờ nằm trong lô gửi.",
  consent_erased: "Đã xóa địa chỉ và tên; chỉ giữ dấu để không liên hệ lại.",
  case_created: "Đã tạo Việc.",
  app_decided: "Đã duyệt trên ONE. App sẽ làm ở lượt đồng bộ kế tiếp.",
  // ONE-186: the owner's requests to departments
  request_created: "Đã gửi yêu cầu. Mỗi dòng thành một Việc cho phòng ban, xong hết thì anh/chị nghiệm thu.",
  request_created_plan: "Đã gửi yêu cầu. Agent CEO đang đề xuất cách chia việc: tải lại trang sau ít phút để xem và tạo Việc.",
  request_plan: "Đã nhờ agent CEO đề xuất cách chia việc: tải lại trang sau ít phút.",
  request_items: "Đã thêm Việc vào yêu cầu. Brief nháp cho app (nếu có) chờ anh/chị gửi ở trang Giao việc cho app.",
  request_accept: "Đã nghiệm thu yêu cầu.",
  request_redo: "Đã giao lại: thêm vòng mới với các Việc vừa nhập.",
  request_cancel: "Đã hủy yêu cầu và các Việc còn mở.",
  case_moved: "Đã chuyển bước.",
  case_promised: "Đã ghi lời hứa trả. Việc chờ tới ngày khách hứa rồi tự kiểm tra tiền về.",
  app_scopes: "Đã đổi quyền của app. Khóa giữ nguyên.",
  brief_created: "Đã tạo yêu cầu nháp. Bấm Gửi để app nhận.",
  brief_sent: "Đã gửi. App nhận ở lần đồng bộ kế tiếp.",
  brief_cancelled: "Đã hủy yêu cầu. Lần đồng bộ kế tiếp app sẽ dừng chiến dịch đã tạo cho yêu cầu này (nếu có).",
  app_revoked: "Đã ngắt app. Khóa hết hiệu lực, Việc đang mở của app đã hủy.",
  my_quote_opened: "Đã mở Việc báo giá. Nhập dòng hàng ở thẻ Việc bên dưới.",
  my_quote: "Đã gửi báo giá cho chủ duyệt. Khi chủ duyệt, Việc quay lại bạn để gửi khách.",
  plan_saved: "Đã lưu gói định kỳ.",
  plans_inferred: "Đã đoán lại từ dữ liệu đơn.",
  case_quoted: "Đã ghi báo giá và chuyển bước.",
  case_restocked: "Đã duyệt số lượng nhập. Việc chuyển sang người đặt hàng.",
  case_to_quote: "Đã mở Việc báo giá cho khách này. Việc gọi/chào hàng chờ khách đặt đơn.",
  my_to_quote: "Đã mở Việc báo giá. Nhập dòng hàng ở thẻ Việc báo giá; giá dưới niêm yết hoặc lãi thấp sẽ chờ chủ quyết.",
  inquiry_added: "Đã ghi khách hỏi. Việc trả lời trong 5 phút đã giao cho nhân viên bán hàng.",
  inquiry_stage: "Đã cập nhật khách hỏi.",
  inquiry_contact: "Đã lưu số điện thoại/MST của khách hỏi.",
  prospects_imported: "Đã thêm danh sách. Dòng trùng SĐT/MST hoặc thiếu thông tin liên hệ bị bỏ qua.",
  prospect_result: "Đã ghi kết quả.",
  review_settings: "Đã lưu link đánh giá.",
  effect_settings: "Đã lưu tỷ lệ nhóm đối chứng.",
  send_switch_on: "Đã bật. App gửi tiếp từ lượt kế tiếp.",
  send_switch_off: "Đã tạm dừng. Tin đang chờ được giữ lại tối đa 24 giờ.",
  ai_on_work: "Đã bật. Từ nay Việc nội bộ giao cho AI ở phòng này do agent làm, agent khác kiểm; Việc đang có giữ nguyên người làm.",
  ai_on: "Đã bật AI làm thay. Việc chưa ai nhận của phòng này đã được giao cho AI hoặc cho anh/chị.",
  ai_off: "Đã tắt AI làm thay cho phòng này. Việc đã giao giữ nguyên.",
  ai_sent: "Đã ghi các tin đã gửi. Việc tự sang bước kế.",
  ai_skip: "Đã chuyển các Việc này cho anh/chị tự làm.",
  start_file: "Đã nhận file, ONE đang đọc. Tải lại trang sau khoảng một phút.",
  start_shop: "Đã nối. ONE đang đọc dữ liệu, tải lại trang sau vài phút.",
  process_on: "Đã bật. Việc đầu tiên hiện ở Tất cả việc sau ít phút.",
  process_off: "Đã tắt. ONE không mở Việc mới loại này; Việc đang mở giữ nguyên.",
  menu_short: "Menu chỉ còn 5 mục hay dùng, trên máy này. Bấm Hiện đủ menu ở cuối menu để xem lại tất cả.",
  menu_full: "Đã hiện đủ menu.",
  ai_edited: "Đã lưu tin anh/chị sửa. Sao chép tin mới rồi gửi.",
  wording_on: "Đã đổi mẫu. Tin soạn từ bây giờ dùng câu mới; tin đang chờ thì bấm Soạn lại nếu muốn đổi.",
  wording_off: "Đã bỏ. Tin sau dùng câu cũ.",
  ai_redrafted: "AI đã soạn lại tin theo số liệu mới nhất.",
  ai_zalo: "Đã giao tin cho app gửi Zalo. Gửi xong Việc tự sang bước kế.",
  app_source: "Đã lưu nguồn khách của app. Tin Gửi qua Zalo chỉ đi tới khách của nguồn này.",
  plan_approved: "Đã duyệt. App nhận các dòng đã chọn ở lượt đồng bộ kế tiếp.",
  plan_rejected: "Đã bỏ kế hoạch. App không nhận việc nào của bản này.",
  morning_ok: "Đã duyệt các mục đã chọn.",
  morning_some: "Đã duyệt một phần. Mục còn lại đã đổi trạng thái hoặc hết hạn, xem lại bên dưới.",
  morning_none: "Chưa duyệt được mục nào: các mục đã đổi trạng thái hoặc hết hạn. Xem lại danh sách bên dưới.",
  ai_zalo_many: "Đã giao các tin đã chọn cho app gửi Zalo. Gửi xong Việc tự sang bước kế.",
  ai_zalo_some: "Đã giao một phần cho app gửi Zalo. Tin còn lại nằm ở trang AI làm thay (số nợ đã đổi, số liệu dừng quá 24 giờ, khách chưa có mã ở app, loại tin đang tắt hoặc tin đã gửi). Số nợ đổi thì bấm Soạn lại rồi gửi.",
  ai_zalo_none: "Không tin nào giao được cho app (số nợ đã đổi, số liệu dừng quá 24 giờ, khách chưa có mã ở app, loại tin đang tắt hoặc tin đã gửi). Số nợ đổi thì bấm Soạn lại rồi gửi; còn lại anh/chị tự gửi.",
  ai_zalo_back: "Đã lấy lại tin. App sẽ không gửi tin này.",
  auto_proposed: "Đã gửi quy tắc sang Chờ duyệt. Anh/chị duyệt ở đó thì quy tắc mới chạy.",
  auto_paused: "Đã dừng quy tắc này. Muốn chạy lại phải tạo và duyệt quy tắc mới.",
  auto_stopped: "Đã dừng tất cả tự quyền.",
  ad_plan_created: "Đã gửi kế hoạch quảng cáo cho chủ duyệt chi.",
  ad_plan_decided: "Đã ghi quyết định của chủ.",
  ad_plan_status: "Đã cập nhật trạng thái quảng cáo.",
  ad_spend_saved: "Đã lưu chi phí tuần.",
  new_customers_approved: "Đã duyệt danh sách khách mới. ONE lập hóa đơn từ số đã duyệt.",
  review_result: "Đã ghi kết quả. Người được giới thiệu đã thành khách hỏi (nếu có).",
  my_promise: "Đã ghi lời hứa trả. Việc chờ tới ngày khách hứa rồi tự kiểm tra tiền về.",
  case_noted: "Đã ghi chú.",
  case_assigned: "Đã giao lại.",
  case_cancelled: "Đã hủy Việc.",
  my_accept: "Đã nhận việc.",
  my_start: "Đã ghi: đang làm.",
  my_done: "Đã báo xong. Việc chuyển sang bước tiếp theo (thường là người giao nghiệm thu).",
  my_decline: "Đã trả lại việc. Quản lý sẽ giao cho người khác.",
  staff_saved: "Đã lưu hồ sơ nhân viên.",
  staff_target_set: "Đã đặt chỉ tiêu cho người này. CEO chia lại sẽ giữ nguyên số anh/chị đặt.",
  staff_target_reset: "Đã trả chỉ tiêu về CEO chia.",
  staff_added: "Đã tạo tài khoản. Gửi email và mật khẩu ban đầu cho nhân viên qua kênh riêng (gặp trực tiếp hoặc Zalo cá nhân).",
  staff_locked: "Đã khóa tài khoản: người này bị đăng xuất, Việc đang mở của họ trở về «chưa có người». Bấm «Giao tự động» để giao lại.",
  staff_unlocked: "Đã mở khóa tài khoản.",
  staff_password_set: "Đã đặt mật khẩu mới. Mọi phiên đăng nhập cũ của người này đã bị đăng xuất.",
  staff_assigned: "Đã giao các Việc chưa có người cho nhân viên còn sức chứa của đúng phòng. Việc còn lại là phòng chưa có ai hoặc đã đủ việc.",
  goal_set: "Đã lưu mục tiêu tháng.",
  contract_created: "Đã lưu hợp đồng.",
  contract_saved: "Đã cập nhật hợp đồng.",
  contract_item_done: "Đã đánh dấu xong.",
  contract_item_undone: "Đã bỏ đánh dấu xong.",
  kpi_target_set: "Đã đặt chỉ tiêu (chủ đặt, lần chia sau không ghi đè).",
  kpi_split: "CEO đã chia mục tiêu thành chỉ tiêu từng phòng và từng nhân viên phòng Bán hàng. Chỉ tiêu anh/chị tự đặt được giữ nguyên.",
  withdraw_requested: "Đã tạo yêu cầu gỡ bài (chuyển về nháp). Chủ (owner) duyệt ở trang Chờ duyệt.",
};

export function Notice({ ok, error }) {
  if (typeof error === "string") return <p role="alert">{ERRORS[error] || ERRORS.api}</p>;
  if (typeof ok === "string") return <p role="status">{OKS[ok] || "Đã lưu."}</p>;
  return null;
}

export async function Nav({ role, ledger = false, sales = "" }) {
  const me = (await load("/me")).body;
  const all = withoutPlanPages(navGroups(role, ledger, sales), me?.not_in_plan);
  // ONE-230: the busy owner's five links, or the whole menu with the pages nobody uses yet folded away.
  const may = canShorten(role);
  const short = may && (await cookies()).get(MENU_COOKIE)?.value === "gon";
  const groups = short ? shortGroups(all) : foldUnused(all, may ? me?.unused : []);
  // The flow bar renders right after the side menu, so it sits at the top of every page's content.
  return (
    <>
    <a href="#noi-dung" className="skip-link">Bỏ qua menu</a>
    <nav className="side" aria-label="Menu chính">
      <div className="side-top">
        <Link href="/" className="side-brand"><span className="side-logo" aria-hidden="true">1</span>{BRAND_NAME}</Link>
        <label htmlFor="nav-toggle" className="nav-toggle-label">Menu</label>
      </div>
      <input type="checkbox" id="nav-toggle" className="nav-toggle" />
      <div className="nav-groups">
        <NavLinks groups={groups} />
        {may ? (
          <form method="post" action="/actions/menu" className="nav-size">
            <input type="hidden" name="menu" value={short ? "du" : "gon"} />
            <button type="submit" className="btn-quiet">{short ? "Hiện đủ menu" : "Menu gọn 5 mục"}</button>
          </form>
        ) : null}
        <form method="post" action="/auth/logout" className="nav-logout"><Link href="/account" className="btn-quiet">Đổi mật khẩu</Link> <button type="submit" className="btn-quiet">Đăng xuất</button></form>
      </div>
    </nav>
    <div id="noi-dung" tabIndex={-1} className="skip-target" />
    <FlowBar hrefs={all.flatMap((g) => g.items.map((i) => i.href))} />
    <TableCards />
    </>
  );
}
