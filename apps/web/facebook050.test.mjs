import { test } from "node:test";
import assert from "node:assert/strict";
import { facebookSource } from "./app/lib/forms.mjs";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-050-W3 Facebook Page read source form", () => {
  const token = "EAAB" + "r".repeat(60);
  assert.deepEqual(facebookSource(form({ name: "Facebook Page", page_id: " 102938475610 ", access_token: token })),
    { kind: "facebook_page", entity: "post_metrics", name: "Facebook Page", config: { page_id: "102938475610" }, secret: token });
  for (const bad of [{ page_id: "abc" }, { page_id: "1234" }, { access_token: "short" }, { access_token: `${token} x` }, { name: "" }]) {
    assert.equal(facebookSource(form({ name: "Facebook Page", page_id: "102938475610", access_token: token, ...bad })), null, JSON.stringify(bad));
  }
});
