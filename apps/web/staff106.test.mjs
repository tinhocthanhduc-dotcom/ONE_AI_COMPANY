import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { accountAction } from "./app/lib/staff.mjs";

const ID = "11111111-2222-4333-8444-555555555555";
const PW = "mat-khau-ban-dau-1";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

const ADD = { action: "add", name: " Nguyễn  B ", email: " NV@Abc.vn ", department: "sales", role: "operator", password: PW, password2: PW };

test("NC-106-W1 add account form", () => {
  assert.deepEqual(accountAction(form(ADD)),
    ["/org/staff/accounts", { email: "nv@abc.vn", name: "Nguyễn  B", role: "operator", department: "sales", password: PW }, "staff_added"]);
  assert.equal(accountAction(form({ ...ADD, department: "" }))[1].department, null);
  assert.equal(accountAction(form({ ...ADD, role: "admin" }))[1].role, "admin");
  for (const bad of [{ role: "owner" }, { role: "viewer" }, { department: "owner" }, { department: "Kho!" }, { email: "sai" },
    { email: "a@b" }, { name: " " }]) {
    assert.deepEqual(accountAction(form({ ...ADD, ...bad })), [null, "input"], JSON.stringify(bad));
  }
  assert.deepEqual(accountAction(form({ ...ADD, password2: `${PW}x` })), [null, "staff_password"]);
  assert.deepEqual(accountAction(form({ ...ADD, password: "ngan", password2: "ngan" })), [null, "staff_password"]);
  // A password is never trimmed or changed.
  assert.equal(accountAction(form({ ...ADD, password: ` ${PW} `, password2: ` ${PW} ` }))[1].password, ` ${PW} `);
});

test("NC-106-W2 lock, unlock, new password, assign open", () => {
  assert.deepEqual(accountAction(form({ action: "lock", user_id: ID })), [`/org/staff/${ID}/status`, { status: "suspended" }, "staff_locked"]);
  assert.deepEqual(accountAction(form({ action: "unlock", user_id: ID })), [`/org/staff/${ID}/status`, { status: "active" }, "staff_unlocked"]);
  assert.deepEqual(accountAction(form({ action: "password", user_id: ID, password: PW, password2: PW })),
    [`/org/staff/${ID}/password`, { password: PW }, "staff_password_set"]);
  assert.deepEqual(accountAction(form({ action: "password", user_id: ID, password: PW, password2: "x" })), [null, "staff_password"]);
  assert.deepEqual(accountAction(form({ action: "lock", user_id: "../x" })), [null, "input"]);
  assert.deepEqual(accountAction(form({ action: "promote", user_id: ID })), [null, "input"]);
  assert.deepEqual(accountAction(form({ action: "assign_open" })), ["/org/staff/assign-open", {}, "staff_assigned"]);
  for (const p of ["/org/staff/accounts", "/org/staff/assign-open", `/org/staff/${ID}/status`, `/org/staff/${ID}/password`]) {
    assert.ok(allowedPost(p), p);
  }
  assert.ok(!allowedPost(`/org/staff/${ID}/role`) && !allowedPost("/org/staff/x/status"));
});

test("NC-106-W3 page: account controls for the owner only, never on owners or oneself", () => {
  const page = readFileSync(new URL("./app/staff/page.js", import.meta.url), "utf8");
  assert.match(page, /\{owner \? \(\s*<form method="post" action="\/actions\/staff">\s*<fieldset>\s*<legend>Thêm nhân viên/);
  assert.match(page, /Object\.hasOwn\(ACCOUNT_ROLES, p\.role\) && p\.user_id !== me\.body\?\.user_id/);
  assert.match(page, /type="password" name="password"[^>]*autoComplete="new-password"/);
  assert.doesNotMatch(page, /không tạo qua web/);
  const route = readFileSync(new URL("./app/actions/staff/route.js", import.meta.url), "utf8");
  assert.match(route, /action === null \|\| action === "profile"/);
});
