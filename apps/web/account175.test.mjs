import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { passwordChange } from "./app/lib/account.mjs";

function form(values) {
  const f = new FormData();
  for (const [k, v] of Object.entries(values)) f.set(k, v);
  return f;
}

test("ONE-175 the password path is the only POST outside /org", () => {
  assert.equal(allowedPost("/auth/password"), true);
  for (const bad of ["/auth/login", "/auth/password/x", "/auth/passwords", "/auth/switch-org"]) assert.equal(allowedPost(bad), false, bad);
});

test("ONE-175 password form: 12+ characters, typed twice, different, never trimmed", () => {
  const good = { current_password: "old-password", new_password: " new-password-1 ", new_password_again: " new-password-1 " };
  assert.deepEqual(passwordChange(form(good)), { current_password: "old-password", new_password: " new-password-1 " });
  assert.equal(passwordChange(form({ ...good, new_password_again: "other-password-1" })), null);
  assert.equal(passwordChange(form({ ...good, new_password: "short", new_password_again: "short" })), null);
  assert.equal(passwordChange(form({ ...good, current_password: "" })), null);
  assert.equal(passwordChange(form({ current_password: "same-password-1", new_password: "same-password-1", new_password_again: "same-password-1" })), null);
  assert.equal(passwordChange(form({ ...good, new_password: "x".repeat(1025), new_password_again: "x".repeat(1025) })), null);
});

test("ONE-175 page and action: every role, link next to logout, answers mapped", () => {
  const page = readFileSync("app/account/page.js", "utf8");
  assert.match(page, /action="\/actions\/password-change"/);
  assert.doesNotMatch(page, /role !== /);
  assert.match(page, /autoComplete="current-password"/);
  const nav = readFileSync("app/lib/messages.js", "utf8");
  assert.match(nav, /href="\/account"/);
  const action = readFileSync("app/actions/password-change/route.js", "utf8");
  for (const code of ["password_changed", "password_wrong", "password_toomany", "password_new"]) assert.match(action, new RegExp(code));
  assert.doesNotMatch(action, /console\./);
});
