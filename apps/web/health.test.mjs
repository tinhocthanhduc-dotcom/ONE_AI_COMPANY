import { test } from "node:test";
import assert from "node:assert/strict";
import { apiOnline } from "./app/health.mjs";

test("only a successful valid health response is online", async () => {
  assert.equal(await apiOnline("http://api", async () => ({ok: true, json: async () => ({status: "ok"})})), true);
  assert.equal(await apiOnline("http://api", async () => ({ok: false, json: async () => ({status: "ok"})})), false);
  assert.equal(await apiOnline("http://api", async () => ({ok: true, json: async () => ({status: "bad"})})), false);
  assert.equal(await apiOnline("http://api", async () => { throw new Error("offline"); }), false);
});
