// Main menu, grouped by what the owner does. Visibility rules are the same as the old flat menu:
// everyone signed in: tasks, approvals, agents, profile; operator and up: give a task; admin/owner: the rest;
// the ONE organization (/me says ledger: true) and admin/owner: its ledger, leads and e-invoices;
// owner only: setup. The API still enforces every permission; the menu only hides links.
// ONE-166: pages a business that sells only on Shopee / TikTok Shop does not use (/me says sales_model "marketplace"):
// they need a sales app, customer contacts (the marketplace hides them), debts, contracts or calls to customers.
// Its pages stay: orders, revenue, sales figures, marketing, agents, data sources (Shopee / TikTok file).
// ONE-170/171: the stock book and the profit after marketplace fees are for shops whose sales software keeps no stock
// (marketplace sellers); a business with its own software keeps stock there (its inventory reaches ONE as a source).
export const HIDDEN_FOR_SALES_MODEL = {
  "": new Set(["/stock", "/profit"]),
  marketplace: new Set(["/effect", "/inquiries", "/quotes", "/contracts", "/repurchase", "/new-customers", "/support",
    "/reviews", "/messages", "/prospects", "/consents", "/app-work", "/apps", "/restock", "/repairs"]),
};

// ONE-230: pages with nothing on them yet (/me "unused") move to one folded group at the end; none disappears.
export const UNUSED_TITLE = "Chưa dùng";

export function foldUnused(groups, unused) {
  const empty = new Set(Array.isArray(unused) ? unused : []);
  const moved = groups.flatMap((g) => g.items.filter((i) => empty.has(i.href)));
  if (!moved.length) return groups;
  return [...groups.map((g) => ({ ...g, items: g.items.filter((i) => !empty.has(i.href)) })).filter((g) => g.items.length > 0),
    { title: UNUSED_TITLE, icon: "box", open: false, items: moved }];
}

// ONE-232: pages of channels the organization's plan does not include (/me "not_in_plan") leave the menu.
export function withoutPlanPages(groups, pages) {
  const out = new Set(Array.isArray(pages) ? pages : []);
  if (!out.size) return groups;
  return groups.map((g) => ({ ...g, items: g.items.filter((i) => !out.has(i.href)) })).filter((g) => g.items.length > 0);
}

// ONE-230: the busy owner's menu: the first SHORT_MAX of these the person may see. Chosen per browser (cookie).
export const MENU_COOKIE = "one_menu";
export const SHORT_MAX = 5;
const SHORT = ["/", "/morning", "/approvals", "/my", "/ask", "/effect", "/revenue"];

export function shortGroups(groups) {
  const all = new Map(groups.flatMap((g) => g.items.map((i) => [i.href, i])));
  const items = SHORT.filter((h) => all.has(h)).slice(0, SHORT_MAX).map((h) => all.get(h));
  return [{ title: "Việc của chủ", icon: "home", open: true, items }];
}

export function canShorten(role) {
  return role === "owner" || role === "admin";
}

export function navGroups(role, ledger = false, salesModel = "") {
  const hidden = HIDDEN_FOR_SALES_MODEL[salesModel] || HIDDEN_FOR_SALES_MODEL[""];
  const admin = role === "admin" || role === "owner";
  const canGive = admin || role === "operator"; // POST /org/tasks is operator+ (ONE-077: hidden for viewers)
  // ONE-135: groups follow the owner's day: run the company → work and approvals → the money path
  // (Kinh doanh) → won customers → finding customers → the agent/app workforce → ONE's own books → settings.
  // `icon` names a glyph in NavLinks; `open` groups start expanded (the group of the current page always does).
  const groups = [
    { title: "Điều hành", icon: "home", open: true, items: [["/", "Hôm nay"], admin && ["/ask", "Hỏi ONE"], admin && ["/team", "Đội AI hôm nay"], admin && ["/brief", "Bản tin"], admin && ["/board", "Bảng tuần"], admin && ["/goals", "Mục tiêu & KPI"], admin && ["/metrics", "Số liệu bán hàng"], admin && ["/effect", "Hiệu quả ONE"]] },
    { title: "Việc & duyệt", icon: "check", open: true, items: [role === "owner" && ["/morning", "Duyệt buổi sáng"], admin && ["/action-plans", "Kế hoạch chờ duyệt"], canGive && ["/my", "Việc của tôi"], admin && ["/requests", "Yêu cầu giao phòng ban"], admin && ["/cases", "Tất cả việc"], ["/approvals", "Chờ duyệt"], role === "owner" && ["/ai-staff", "AI làm thay"], admin && ["/outbound", "Thư và bài chờ gửi"]] },
    // ONE-116: Kinh doanh = the path from a question to money (inquiry → quote → order → contract → revenue);
    // Khách hàng = customers already won; finding new customers is Marketing. Shared by every client of ONE.
    { title: "Kinh doanh", icon: "sales", items: [admin && ["/inquiries", "Khách hỏi"], admin && ["/quotes", "Báo giá"], admin && ["/orders", "Đơn hàng"], admin && ["/contracts", "Hợp đồng"], admin && ["/restock", "Nhập hàng"], admin && ["/repairs", "Sửa máy"], admin && ["/stock", "Kho hàng"], admin && ["/revenue", "Doanh thu tháng"], admin && ["/profit", "Lãi thật"]] },
    { title: "Khách hàng", icon: "people", items: [admin && ["/repurchase", "Khách cũ mua lại"], admin && ["/new-customers", "Duyệt khách mới"], admin && ["/support", "Chăm sóc khách"], admin && ["/reviews", "Đánh giá & giới thiệu"], admin && ["/messages", "Tin gửi đi"]] },
    { title: "Marketing", icon: "megaphone", items: [admin && ["/channel-board", "Số liệu theo kênh"], admin && ["/prospects", "Tìm khách quanh đây"], admin && ["/ads", "Quảng cáo Google"], admin && ["/content-plan", "Lịch nội dung"], admin && ["/channels", "Kênh đăng bài"], admin && ["/consents", "Sổ đồng ý nhận tin"]] },
    { title: "Agent & app", icon: "bot", items: [canGive && ["/tasks/new", "Giao việc cho agent"], ["/tasks", "Việc đã giao"], ["/agents", "Đội agent"], admin && ["/schedules", "Lịch chạy tự động"], admin && ["/app-work", "Giao việc cho app"], admin && ["/costs", "Chi phí AI"]] },
    { title: "Công ty ONE", icon: "book", items: [admin && ledger && ["/ledger", "Sổ cái ONE"], admin && ledger && ["/one-leads", "Khách tiềm năng ONE"], admin && ledger && ["/einvoice", "Hóa đơn điện tử"]] },
    { title: "Thiết lập", icon: "gear", items: [admin && ["/start", "Bắt đầu"], ["/profile", "Hồ sơ doanh nghiệp"], admin && ["/staff", "Nhân viên"], admin && ["/sources", "Nguồn dữ liệu"], admin && ["/health", "Sức khỏe hệ thống"], role === "owner" && ["/apps", "App kết nối"], role === "owner" && ["/setup", "Chính sách & ngân sách"]] },
  ];
  return groups
    .map((g) => ({ title: g.title, icon: g.icon, open: Boolean(g.open), items: g.items.filter((i) => i && !hidden.has(i[0])).map(([href, label]) => ({ href, label })) }))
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
