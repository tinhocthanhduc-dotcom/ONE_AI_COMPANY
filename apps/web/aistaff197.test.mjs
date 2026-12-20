import { test } from "node:test";
import assert from "node:assert/strict";
import { draftKind, draftKindLabel } from "./app/lib/aistaffview.mjs";

test("NC-197-W1 review-ask messages have their own kind chip", () => {
  assert.equal(draftKind({ template: "review_ask.ask" }), "review_ask");
  assert.equal(draftKindLabel("review_ask"), "Xin đánh giá");
});
