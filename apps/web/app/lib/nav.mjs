// Main menu, grouped by what the owner does. Visibility rules are the same as the old flat menu:
// everyone signed in: tasks, approvals, agents, profile; operator and up: give a task; admin/owner: the rest;
// the ONE organization (/me says ledger: true) and admin/owner: its ledger, leads and e-invoices;
// owner only: setup. The API still enforces every permission; the menu only hides links.
export function navGroups(role, ledger = false) {
  const admin = role === "admin" || role === "owner";
  const canGive = admin || role === "operator"; // POST /org/tasks is operator+ (ONE-077: hidden for viewers)
  const groups = [
    { title: "Tổng quan", items: [["/", "Trang chủ"], canGive && ["/my", "Việc của tôi"], admin && ["/brief", "Bản tin"], admin && ["/board", "Bảng tuần"], admin && ["/cases", "Việc"], admin && ["/goals", "Mục tiêu & KPI"]] },
    { title: "Cần duyệt", items: [["/approvals", "Chờ duyệt"], admin && ["/outbound", "Thư và bài chờ gửi"]] },
    { title: "Agent", items: [canGive && ["/tasks/new", "Giao việc"], ["/tasks", "Việc đã giao"], ["/agents", "Đội agent"], admin && ["/schedules", "Lịch chạy tự động"]] },
    // ONE-098: Khách hỏi (every organization's inquiry funnel) first. ONE-094: sales pages shared by every client of ONE (no business-specific modules such as recurring ink).
    { title: "Kinh doanh", items: [admin && ["/inquiries", "Khách hỏi"], admin && ["/prospects", "Tìm khách quanh đây"], admin && ["/reviews", "Đánh giá & giới thiệu"], admin && ["/ads", "Quảng cáo Google"], admin && ["/new-customers", "Duyệt khách mới"], admin && ["/revenue", "Doanh thu tháng"], admin && ["/contracts", "Hợp đồng"], admin && ["/metrics", "Số liệu bán hàng"]] },
    { title: "Khách hàng", items: [admin && ["/support", "Chăm sóc khách"]] },
    { title: "Marketing", items: [admin && ["/content-plan", "Lịch nội dung"], admin && ["/channels", "Kênh đăng bài"], admin && ["/consents", "Sổ đồng ý nhận tin"]] },
    { title: "Công ty ONE", items: [admin && ledger && ["/ledger", "Sổ cái ONE"], admin && ledger && ["/one-leads", "Khách tiềm năng ONE"], admin && ledger && ["/einvoice", "Hóa đơn điện tử"]] },
    { title: "Thiết lập", items: [["/profile", "Hồ sơ doanh nghiệp"], admin && ["/sources", "Nguồn dữ liệu"], admin && ["/staff", "Nhân viên"], admin && ["/costs", "Chi phí AI"], role === "owner" && ["/apps", "App kết nối"], role === "owner" && ["/setup", "Thiết lập"]] },
  ];
  return groups
    .map((g) => ({ title: g.title, items: g.items.filter(Boolean).map(([href, label]) => ({ href, label })) }))
    .filter((g) => g.items.length > 0);
}

// The menu link for a path: the longest href equal to it or a parent of it ("/tasks/<id>" → "/tasks",
// "/tasks/new" → "/tasks/new"). "/" matches only itself.
export function activeHref(pathname, hrefs) {
  let best = null;
  for (const href of hrefs) {
    const hit = pathname === href || (href !== "/" && pathname.startsWith(`${href}/`));
    if (hit && (!best || href.length > best.length)) best = href;
  }
  return best;
}
