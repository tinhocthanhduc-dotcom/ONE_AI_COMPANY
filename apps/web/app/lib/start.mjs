// ONE-231: "Bắt đầu", a new business loads its data and turns on its first processes in one sitting.
import { SOURCE_ENTITIES, field, oneOf } from "./forms.mjs";

// First line of the sample file of each kind of data; the API finds every one of these columns by itself (NC-231-02).
export const TEMPLATES = {
  products: "Mã hàng;Tên hàng;Nhóm hàng;ĐVT;Giá bán;Giá vốn", // template
  customers: "Mã khách hàng;Tên khách hàng;Điện thoại;Mã số thuế;Nhóm khách hàng;Tỉnh thành", // template
  orders: "Mã hóa đơn;Thời gian;Mã khách hàng;Khách cần trả;Giảm giá;Trạng thái;Kênh bán", // template
  inventory: "Mã hàng;Tồn kho;Tồn nhỏ nhất", // template
  receivables: "Mã hóa đơn;Mã khách hàng;Còn nợ;Hạn trả", // template
};
// In the order to load them: orders and debts point at customers, stock at products.
export const FILES = ["customers", "products", "orders", "receivables", "inventory"];
const WHY = {
  customers: "Để biết ai mua, ai nợ.", products: "Để biết bán gì.", orders: "Để nhắc khách cũ mua lại và xin đánh giá.",
  receivables: "Để nhắc nợ. Cần cột Hạn trả thì ONE mới biết khoản nào đến hạn.", inventory: "Để nhắc nhập hàng. Mỗi mã hàng một dòng.",
};
const PROCESSES = {
  collect: ["Nhắc nợ đến hạn", "Mỗi khoản nợ tới hạn thành một Việc, có sẵn tin nhắc."],
  repurchase: ["Mời khách cũ mua lại", "Khách tới kỳ mua lại thành một Việc, dựa vào nhịp mua trước đây."],
  review_ask: ["Xin đánh giá sau đơn", "Vài ngày sau khi khách mua, một Việc nhắc hỏi thăm và xin đánh giá."],
  // ONE-243: these ran for every organization before; each now has its own switch.
  sales_push: ["Gọi lại khách lâu không mua, chào khách lớn", "Khách bỏ lâu và khách mua nhiều thành Việc gọi cho bán hàng."],
  restock: ["Nhắc nhập hàng", "Mã hàng sắp hết thành một Việc nhập hàng theo nhà cung cấp, chờ chủ duyệt."],
  repair: ["Gọi khách sắp hết bảo hành", "Máy sắp hết bảo hành thành một Việc gọi khách. Cần dữ liệu máy đã bán."],
  auto_plan: ["Kế hoạch tháng và tuần ONE tự lập", "Từ ngày 25 ONE lập kế hoạch tháng sau, mỗi thứ Hai lập việc tuần, gửi chủ xem."],
  day_plan: ["Kế hoạch ngày, CEO tự chia việc", "Mỗi tối agent CEO chia việc ngày mai cho các phòng. Tốn lượt model; nên có người ở từng phòng."],
};
const SHOPS = { kiotviet: "KiotViet", sapo: "Sapo" };
const RUN = { queued: "đang chờ đọc", running: "đang đọc", succeeded: "đã đọc", failed: "đọc lỗi", cancelled: "đã hủy" };
const count = (v) => (Number.isSafeInteger(v) && v >= 0 ? v : 0);
const list = (v) => (Array.isArray(v) ? v : []);

// "Mã hóa đơn" for ("orders", "external_id"): the name in the sample file, else the name used on Nguồn dữ liệu.
export function columnName(entity, key) {
  return SOURCE_ENTITIES[entity]?.fields.find(([k]) => k === key)?.[1] || "";
}

export function sampleFile(entity) {
  return Object.hasOwn(TEMPLATES, entity) ? `\ufeff${TEMPLATES[entity]}\r\n` : null;
}

export function pageView(res) {
  const b = res?.status === 200 && res.body && typeof res.body === "object" ? res.body : null;
  if (!b) return null;
  const by = new Map(list(b.entities).map((e) => [e?.entity, list(e?.sources)]));
  const files = FILES.map((key) => {
    const sources = by.get(key) ?? [];
    const s = sources[0];
    const lines = sources.map((x) => {
      const rows = x?.run === "succeeded" ? `: ${count(x.rows_written)} dòng${count(x.rows_skipped) ? `, bỏ qua ${count(x.rows_skipped)}` : ""}` : "";
      return `${SHOPS[x?.kind] || (x?.kind === "xlsx_upload" ? "File" : "Nguồn khác")}, ${RUN[x?.run] || "chưa đọc"}${rows}`;
    });
    // What ONE took from the file, so a wrong guess is seen: "Khách cần trả → Tổng tiền".
    const columns = Object.entries(s?.columns && typeof s.columns === "object" ? s.columns : {})
      .filter(([k, v]) => columnName(key, k) && typeof v === "string").map(([k, v]) => `${v} → ${columnName(key, k)}`);
    return { key, columns, label: SOURCE_ENTITIES[key].label, why: WHY[key], lines, failed: sources.some((x) => x?.run === "failed"),
      reading: sources.some((x) => x?.run === "queued" || x?.run === "running"),
      canUpload: sources.length === 0 || (sources.length === 1 && s?.kind === "xlsx_upload"),
      missing: [...new Set(sources.flatMap((x) => list(x?.missing)))].map((k) => columnName(key, k)).filter(Boolean) };
  });
  const shops = [...new Set([...by.values()].flat().map((s) => SHOPS[s?.kind]).filter(Boolean))];
  // ONE-245: Việc nobody has yet, by department; the names come from ONE's own list of departments.
  // ONE-247: by what "AI làm thay" can still do there: off (can be switched on), on (the rest waits), none (needs a person).
  const waiting = list(b.unassigned).map((u) => ({ name: typeof u?.department_name === "string" ? u.department_name.trim().slice(0, 40) : "", n: count(u?.count),
    ai: ["on", "off"].includes(u?.ai) ? u.ai : "none" })).filter((u) => u.name && u.n > 0).slice(0, 12);
  const of = (ai) => waiting.filter((u) => u.ai === ai).map((u) => u.name);
  return {
    unassigned: { total: waiting.reduce((sum, u) => sum + u.n, 0), names: waiting.map((u) => `${u.name} ${u.n}`), off: of("off"), on: of("on"), none: of("none") },
    files, shops, empty: files.every((f) => f.lines.length === 0), reading: files.some((f) => f.reading),
    processes: list(b.processes).filter((p) => Object.hasOwn(PROCESSES, p?.key)).map((p) => ({ key: p.key, title: PROCESSES[p.key][0],
      note: PROCESSES[p.key][1], on: p.enabled === true, would: p.enabled === true || p.would_open === null ? null : count(p.would_open) })),
  };
}

// Forms of the page → [API path, body]; null when a field is missing or wrong. The API checks everything again.
export function startAction(form) {
  const op = oneOf(form, "op", ["shop", "process"]);
  if (op === "process") {
    const key = oneOf(form, "key", Object.keys(PROCESSES));
    const to = oneOf(form, "to", ["on", "off"]);
    return key && to ? ["/org/start/processes", { key, enabled: to === "on" }] : null;
  }
  if (op !== "shop") return null;
  const kind = oneOf(form, "kind", Object.keys(SHOPS));
  const shop = field(form, "shop", 100)?.toLowerCase().replace(/^https?:\/\//, "").replace(/(\.mysapo\.net|\.kiotviet\.vn)\/?$/, "");
  const id = field(form, "key_id", 100);
  const secret = field(form, "key_secret", 200);
  return kind && shop && id && secret ? ["/org/start/shop", { kind, shop, secret: `${id}:${secret}` }] : null;
}

// What the API said about a refused file, as page parameters: only known fields travel in the address.
export function missingParam(entity, detail) {
  const m = /^Missing columns: ([a-z_,]{1,200})$/.exec(typeof detail === "string" ? detail : "");
  const keys = m ? m[1].split(",").filter((k) => columnName(entity, k)) : [];
  return keys.length ? `/start?loai=${entity}&thieu=${keys.join(",")}` : null;
}

export function missingView(query) {
  const entity = typeof query?.loai === "string" && FILES.includes(query.loai) ? query.loai : null;
  const names = entity && typeof query.thieu === "string" ? query.thieu.split(",").slice(0, 10).map((k) => columnName(entity, k)).filter(Boolean) : [];
  return names.length ? { file: SOURCE_ENTITIES[entity].label, names, sample: entity } : null;
}
