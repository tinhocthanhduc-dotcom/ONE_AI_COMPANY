// ONE-210: decision cards with money on the home page, from GET /org/money-cards (owner only). Plain view data; the
// "send" form posts the ticked ids to the same action as the "AI làm thay" page. React renders the strings as text.
import { isUuid } from "./api.mjs";
import { MAX_DECIDE } from "./aistaff.mjs";
import { partHref } from "./aistaffview.mjs";
import { vnShort } from "./home.mjs";
import { formatVnd, text } from "./report.mjs";

const int = (v) => (Number.isInteger(v) && v > 0 ? v : 0);

const KIND = {
  collect: { title: "Nhắc nợ", sum: "tổng nợ", each: "nợ" },
  repurchase: { title: "Mời khách cũ mua lại", sum: "đơn gần nhất cộng lại", each: "đơn gần nhất" },
  quote: { title: "Nhắc báo giá", sum: "", each: "" },
  review_ask: { title: "Xin đánh giá", sum: "", each: "" },
  calls: { title: "Gọi khách hôm nay", sum: "nợ và đơn gần nhất của các khách này", each: "đơn gần nhất" },
};

// Lines saying why some messages are not in the button, so no message disappears silently.
function notes(c) {
  const out = [];
  if (int(c.hand)) {
    const why = c.paused === true ? "loại tin này đang tắt ở Tin gửi đi" : "app không gửi Zalo được";
    out.push(`${c.hand} tin ${why}${int(c.hand_minor) ? ` (${formatVnd(c.hand_minor)})` : ""}: anh/chị sao chép gửi tay hoặc gọi`);
  }
  if (int(c.changed)) out.push(`${c.changed} tin có số nợ đã đổi: bấm Soạn lại trước khi gửi`);
  if (int(c.with_app)) out.push(`${c.with_app} tin app đang gửi`);
  return out;
}

export function moneyCards(res) {
  const cards = res?.status === 200 && Array.isArray(res.body?.cards) ? res.body.cards : null;
  if (!cards) return null;
  return cards.filter((c) => typeof c?.kind === "string" && Object.hasOwn(KIND, c.kind)).map((c) => {
    const k = KIND[c.kind];
    const calls = c.kind === "calls";
    const items = (Array.isArray(c.items) ? c.items : [])
      .filter((i) => isUuid(calls ? i?.case_id : i?.id) && isUuid(i?.case_id)).slice(0, MAX_DECIDE)
      .map((i) => ({
        id: calls ? i.case_id : i.id,
        href: `/cases/${i.case_id}`,
        title: text(i.title) || "(không tên)",
        body: text(i.body),
        amount: int(i.amount_minor) ? `${i.debt === true ? "nợ" : k.each} ${formatVnd(i.amount_minor)}`.trim() : "",
      }));
    const stale = c.stale === true;
    return {
      key: c.kind, title: k.title, calls, items, stale,
      // One button only when there is something to send and the figures are fresh.
      send: !calls && !stale && items.length > 0,
      count: items.length,
      more: Math.max(int(c.ready) - items.length, 0),
      sum: int(c.amount_minor) && k.sum ? `${k.sum} ${formatVnd(c.amount_minor)}` : "",
      notes: notes(c),
      syncedAt: typeof c.synced_at === "string" ? vnShort(c.synced_at) : "",
      href: calls ? partHref("calls", "") : partHref("drafts", c.kind),
    };
  });
}
