import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { WEB_DECIDABLE } from "./app/lib/forms.mjs";
import { AUTO, CHANNEL, OPS, ZALO_PROBLEM, autoSent } from "./app/lib/aistaff.mjs";

// ONE-149 (C12, GOVERNANCE v0.5 A+): rules proposed on "AI làm thay", decided by the owner on Chờ duyệt.
const ID = "11111111-2222-4333-8444-555555555555";
const GOOD = { kind: "collect_remind", daily_limit: "10", max_amount_minor: "5000000", send_from_hour: "8", send_to_hour: "20", valid_days: "30" };

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-149-W1 rule form: dry run unless chosen (ONE-225), inside the law's limits", () => {
  assert.deepEqual(OPS.rule(form(GOOD)), ["/org/autonomy/rules", { kind: "collect_remind", channel: "dry_run", daily_limit: 10,
    max_amount_minor: 5000000, send_from_hour: 8, send_to_hour: 20, valid_days: 30 }, "auto_proposed"]);
  assert.equal(OPS.rule(form({ ...GOOD, channel: "app_zalo" }))[1].channel, "app_zalo");
  for (const bad of [{ channel: "zns" }, { channel: "" }, { kind: "repurchase" }, { daily_limit: "0" }, { daily_limit: "201" }, { max_amount_minor: "5000001" },
    { max_amount_minor: "-1" }, { send_from_hour: "7" }, { send_to_hour: "21" }, { send_from_hour: "12", send_to_hour: "12" },
    { valid_days: "31" }, { valid_days: "1.5" }, { daily_limit: "1e2" }]) {
    assert.equal(OPS.rule(form({ ...GOOD, ...bad })), null, JSON.stringify(bad));
  }
  assert.equal(AUTO.maxAmount, 5_000_000);
});

test("NC-149-W2 pause / stop all, allowed API paths", () => {
  assert.deepEqual(OPS.pause(form({ rule: ID })), [`/org/autonomy/rules/${ID}/pause`, {}, "auto_paused"]);
  assert.equal(OPS.pause(form({ rule: "x" })), null);
  assert.deepEqual(OPS.stop_all(form({})), ["/org/autonomy/stop-all", {}, "auto_stopped"]);
  for (const p of ["/org/autonomy/rules", `/org/autonomy/rules/${ID}/pause`, "/org/autonomy/stop-all"]) assert.ok(allowedPost(p), p);
  assert.ok(!allowedPost(`/org/autonomy/rules/${ID}/activate`));
  assert.ok(!allowedPost(`/org/autonomy/rules/${ID}`));
});

test("NC-149-W3 approvals: autonomy.rule decided on the web by the owner only", () => {
  assert.ok(WEB_DECIDABLE.includes("autonomy.rule"));
  const page = readFileSync("app/approvals/page.js", "utf8");
  assert.match(page, /r\.action_type\.startsWith\("autonomy\."\) && !owner \? <p>Chỉ chủ \(owner\) duyệt được quy tắc/);
  const route = readFileSync("app/actions/ai-staff/route.js", "utf8");
  assert.match(route, /r\.status === 201/);
  const ai = readFileSync("app/ai-staff/page.js", "utf8");
  assert.match(ai, /load\("\/org\/autonomy"\)/);
  assert.match(ai, /Dừng tất cả tự quyền/);
  assert.match(ai, /Đã tự làm hôm nay/);
});

test("NC-150-W1 amount box accepts 5,000,000 (step 1000 counted from min 1000)", () => {
  const ai = readFileSync("app/ai-staff/page.js", "utf8");
  const m = ai.match(/name="max_amount_minor" min=\{(\d+)\} max=\{AUTO\.maxAmount\} step=\{(\d+)\}/);
  assert.ok(m);
  const [min, step] = [Number(m[1]), Number(m[2])];
  assert.equal((AUTO.maxAmount - min) % step, 0);
  assert.equal((3_000_000 - min) % step, 0);
});

test("NC-225-W1 real sending is chosen, never the default, and said plainly", () => {
  assert.deepEqual(Object.keys(CHANNEL), ["dry_run", "app_zalo"]);
  assert.deepEqual(Object.keys(ZALO_PROBLEM), ["no_app", "many_apps", "no_source", "app_old"]);
  const ai = readFileSync("app/ai-staff/page.js", "utf8");
  assert.match(ai, /<select name="channel" defaultValue="dry_run">/);
  assert.match(ai, /value="app_zalo" disabled=\{zaloProblem !== null\}/);
  assert.doesNotMatch(ai, /ONE không tự gửi tin nào/);
  assert.match(readFileSync("app/approvals/page.js", "utf8"), /GỬI THẬT qua Zalo tới khách/);
  assert.equal(autoSent({ mode: "dry_run", zalo: "sent" }), "Chạy thử (chưa gửi)");
  assert.equal(autoSent({ mode: "app_zalo", zalo: "sent" }), "Đã gửi qua Zalo");
  assert.match(autoSent({ mode: "app_zalo", zalo: "cancelled" }), /chưa gửi/);
  assert.equal(autoSent({ mode: "app_zalo", zalo: null }), "Chưa rõ kết quả gửi");
});
