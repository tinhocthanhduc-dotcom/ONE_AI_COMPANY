import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { PROFILE_FIELDS, profileDocument } from "./app/lib/forms.mjs";

const form = (entries) => { const f = new FormData(); for (const [k, v] of Object.entries(entries)) f.set(k, v); return f; };

test("NC-033-07 profile form is validated with the API limits before any call", () => {
  const doc = profileDocument(form({ name: "  Công ty Thử ", industry: "Bán lẻ", notes: "" }));
  assert.deepEqual(doc, { currency: "VND", timezone: "Asia/Ho_Chi_Minh", name: "Công ty Thử", industry: "Bán lẻ",
    offerings: "", target_customers: "", region: "", tone: "", notes: "", quote_url: "", sales_model: "" });
  for (const [name, , max] of PROFILE_FIELDS) {
    assert.notEqual(profileDocument(form({ [name]: "x".repeat(max) })), null, name);
    assert.equal(profileDocument(form({ [name]: "x".repeat(max + 1) })), null, name);
  }
  const f = new FormData(); f.set("name", new Blob(["x"]));
  assert.equal(profileDocument(f), null);
  // Extra form fields never reach the document (the API forbids unknown keys).
  assert.equal("action" in profileDocument(form({ action: "send_email" })), false);
});

test("NC-033-08 only the profile endpoint is added to the POST allowlist; page edits only for owner", () => {
  assert.equal(allowedPost("/org/business-profile"), true);
  for (const bad of ["/org/business-profile/current", "/org/business-profile/x", "/org/business-profiles"]) assert.equal(allowedPost(bad), false, bad);
  const page = readFileSync(new URL("./app/profile/page.js", import.meta.url), "utf8");
  assert.match(page, /const owner = me\.body\?\.role === "owner"/);
  assert.match(page, /owner \? \(\s*<form method="post" action="\/actions\/profile-save">/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
});
