import { apiPost } from "../../lib/api.mjs";
import { errorCode, formAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { OPS, zaloManyOk } from "../../lib/aistaff.mjs";

// ONE-139: turn "AI làm thay" on/off for a department; mark AI-written messages sent (or "I do it myself").
export const POST = formAction(async ({ form, token, headers }) => {
  const page = { home: "/", morning: "/morning" }[form.get("back")] || "/ai-staff"; // ONE-210, 222: the card's page
  const words = form.get("part") === "words"; // ONE-229: back to the tab "Mẫu tin"
  const back = words ? "/ai-staff?xem=words" : page;
  const op = form.get("op");
  const build = typeof op === "string" && Object.hasOwn(OPS, op) ? OPS[op] : null;
  const request = build ? build(form) : null;
  if (!request) return { back, error: "input" };
  const [path, body, ok] = request;
  const r = await apiPost(path, token, body, { headers: forwardIpHeader(headers) });
  return r.status === 200 || r.status === 201 ? { back, ok: zaloManyOk(ok, r.body) } : { back, status: r.status, error: words && r.status === 422 ? "wording" : errorCode(r.status) };
});
