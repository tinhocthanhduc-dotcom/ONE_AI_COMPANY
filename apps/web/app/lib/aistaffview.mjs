// ONE-151: "AI làm thay" page in four parts (mẫu anh duyệt 12/12): which part to show and how to label a message.

export const PARTS = [
  { key: "drafts", label: "Tin chờ gửi" },
  { key: "calls", label: "Anh gọi hôm nay" },
  { key: "words", label: "Mẫu tin" },
  { key: "auto", label: "Tự quyền (A+)" },
  { key: "depts", label: "Phòng giao AI" },
];

// Kind of a prepared message, from its template key ("collect.remind1" → Nhắc nợ).
export const DRAFT_KINDS = { collect: "Nhắc nợ", repurchase: "Mời mua lại", quote: "Nhắc báo giá", review_ask: "Xin đánh giá" };

export function draftKind(d) {
  const key = typeof d?.template === "string" ? d.template.split(".")[0] : "";
  return Object.hasOwn(DRAFT_KINDS, key) ? key : "other";
}

export function draftKindLabel(key) {
  return Object.hasOwn(DRAFT_KINDS, key) ? DRAFT_KINDS[key] : "Tin khác";
}

// ?xem= when it names a part; otherwise the first part with something to do (messages, then calls), else the messages.
export function pickPart(xem, counts) {
  if (PARTS.some((p) => p.key === xem)) return xem;
  if (counts.drafts > 0) return "drafts";
  if (counts.calls > 0) return "calls";
  return "drafts";
}

// Kind chips for the messages; an unknown ?loai= shows every kind.
export function pickKind(drafts, loai) {
  const kinds = [];
  for (const d of drafts) {
    const key = draftKind(d);
    const found = kinds.find((k) => k.key === key);
    if (found) found.count += 1;
    else kinds.push({ key, label: draftKindLabel(key), count: 1 });
  }
  const kind = kinds.some((k) => k.key === loai) ? loai : "";
  return { kinds, kind, shown: drafts.filter((d) => !kind || draftKind(d) === kind) };
}

export function partHref(part, kind) {
  const q = new URLSearchParams();
  if (part) q.set("xem", part);
  if (kind) q.set("loai", kind);
  const s = q.toString();
  return s ? `/ai-staff?${s}` : "/ai-staff";
}
