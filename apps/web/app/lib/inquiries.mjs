// ONE-098: inquiries ("khách hỏi") of every organization, checked before anything reaches the API (the API is
// the authority: staff move only inquiries whose case is theirs; the list with phones is admin+).
import { field, oneOf, uuid } from "./forms.mjs";

export const SOURCES = { phone_call: "Gọi điện", zalo: "Zalo", facebook: "Facebook", website: "Website", google_maps: "Google Maps",
  google_ads: "Quảng cáo Google", walk_in: "Đến cửa hàng", referral: "Người quen giới thiệu", field_visit: "Đi gặp tận nơi", other: "Khác" };
export const STAGES = { new: "Mới, chưa trả lời", replied: "Đã trả lời", quoted: "Đã báo giá", won: "Đã chốt đơn", lost: "Không mua" };
const ORDER = ["new", "replied", "quoted", "won"];

function optional(f, name, max) {
  const raw = f.get(name);
  if (raw === null || raw === "") return "";
  return field(f, name, max);
}

// Stages a person may move an open inquiry to (forward only; "lost" needs a reason).
export function nextStages(stage) {
  const i = ORDER.indexOf(stage);
  return i < 0 || stage === "won" ? [] : [...ORDER.slice(i + 1), "lost"];
}

// op -> (form) => [path, body, okCode] or null when the input is invalid.
export const OPS = {
  add: (f) => {
    const name = field(f, "name", 200);
    const source = oneOf(f, "source", Object.keys(SOURCES));
    const phone = optional(f, "phone", 20);
    const taxCode = optional(f, "tax_code", 20);
    const detail = optional(f, "source_detail", 100);
    const need = optional(f, "need", 1000);
    const campaign = optional(f, "campaign_code", 40);
    if (!name || !source || phone === null || taxCode === null || detail === null || need === null || campaign === null) return null;
    if (!phone && !taxCode) return null; // someone to call back, or a tax code to match the first order
    if (phone && !/^[+0-9 .()-]{9,20}$/.test(phone)) return null;
    if (taxCode && !/^\d{10}(-\d{3})?$/.test(taxCode.replace(/\s/g, ""))) return null;
    const body = { name, source, source_detail: detail, need };
    if (phone) body.phone = phone;
    if (taxCode) body.tax_code = taxCode.replace(/\s/g, "");
    if (campaign) {
      // ONE-113: the code the customer read out (marketing campaign), e.g. "td 136x" -> "TD136X".
      const code = campaign.replace(/\s/g, "").toUpperCase();
      if (!/^[A-Z0-9][A-Z0-9-]{1,23}$/.test(code) || !/[A-Z]/.test(code)) return null; // digits only: a phone number
      body.campaign_code = code;
    }
    return ["/org/inquiries", body, "inquiry_added"];
  },
  stage: (f) => {
    const id = uuid(f, "inquiry_id");
    const stage = oneOf(f, "stage", Object.keys(STAGES).filter((s) => s !== "new"));
    if (!id || !stage) return null;
    const body = { stage };
    if (stage === "lost") {
      const reason = field(f, "lost_reason", 300);
      if (!reason) return null;
      body.lost_reason = reason;
    }
    return [`/org/inquiries/${id}/stage`, body, "inquiry_stage"];
  },
};

// Where to go back after a form: only the two pages that post here.
export function backTo(raw) {
  return raw === "/my" ? "/my" : "/inquiries";
}
