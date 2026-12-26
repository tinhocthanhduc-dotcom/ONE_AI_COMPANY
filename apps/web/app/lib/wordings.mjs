// ONE-229: the wording of AI-written messages. The API keeps {khach}, {so_tien}…; people see and type [tên khách].
import { isUuid } from "./api.mjs";
import { oneOf, uuid } from "./forms.mjs";

// Must match wording.LABELS and wording.TITLES in the API (the API is the authority).
export const SLOTS = { khach: "tên khách", cong_ty: "tên công ty", so_tien: "số tiền", den_han: "ngày đến hạn",
  qua_han: "số ngày quá hạn", hang: "hàng khách mua", link: "link đánh giá" };
export const TEMPLATE_KEYS = ["collect.remind1", "collect.remind2", "collect.remind3", "collect.call_msg", "repurchase.contact",
  "repurchase.follow_up", "quote.follow_up", "review_ask.ask"];
export const MAX_WORDING = 700;
const BY_LABEL = Object.fromEntries(Object.entries(SLOTS).map(([k, v]) => [v, k]));

export function shown(value) {
  return typeof value === "string" ? value.replace(/\{([a-z_]+)\}/g, (m, k) => (Object.hasOwn(SLOTS, k) ? `[${SLOTS[k]}]` : m)) : "";
}

export function stored(value) {
  return value.normalize("NFC").replace(/\[\s*([^\][]+?)\s*\]/g, (m, l) => {
    const label = l.toLowerCase().replace(/\s+/g, " ");
    return Object.hasOwn(BY_LABEL, label) ? `{${BY_LABEL[label]}}` : m;
  });
}

function after(f) { // may be empty: the sentence is dropped
  const value = f.get("after");
  if (typeof value !== "string") return null;
  const text = stored(value.trim());
  return text.length <= MAX_WORDING ? text : null;
}

export const WORDING_OPS = {
  "wording-use": (f) => {
    const id = uuid(f, "wording");
    const text = after(f);
    return id && text !== null ? [`/org/agent-staff/wordings/${id}`, { on: true, after: text }, "wording_on"] : null;
  },
  "wording-off": (f) => {
    const id = uuid(f, "wording");
    return id ? [`/org/agent-staff/wordings/${id}`, { on: false }, "wording_off"] : null;
  },
  "wording-edit": (f) => {
    const template = oneOf(f, "template", TEMPLATE_KEYS);
    const before = f.get("before");
    const text = after(f);
    if (!template || typeof before !== "string" || !before || before.length > 1500 || text === null) return null;
    return ["/org/agent-staff/wordings", { template, before, after: text }, "wording_on"];
  },
};

// What the page shows, from GET /org/agent-staff/wordings; anything malformed is left out.
export function wordingView(body) {
  const list = Array.isArray(body?.templates) ? body.templates : [];
  const templates = list.filter((t) => TEMPLATE_KEYS.includes(t?.template)).map((t) => {
    const rows = (Array.isArray(t.wordings) ? t.wordings : []).filter((w) => isUuid(w?.id) && typeof w.from === "string" && typeof w.to === "string");
    return { key: t.template, title: typeof t.title === "string" ? t.title : t.template,
      sentences: (Array.isArray(t.sentences) ? t.sentences : []).filter((s) => typeof s === "string" && s),
      slots: (Array.isArray(t.slots) ? t.slots : []).filter((s) => Object.hasOwn(SLOTS, s)).map((s) => `[${SLOTS[s]}]`),
      dropped: t.often_dropped === true ? { sent: Number(t.sent) || 0, skipped: Number(t.skipped) || 0 } : null,
      proposed: rows.filter((w) => w.status === "proposed"), active: rows.filter((w) => w.status === "active"),
      off: rows.filter((w) => w.status === "off") };
  });
  return { templates, proposed: templates.flatMap((t) => t.proposed.map((w) => ({ ...w, key: t.key, title: t.title }))) };
}
