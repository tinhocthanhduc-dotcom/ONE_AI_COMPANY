import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

test("NC-137-01 skip link is the first thing in the page frame and lands on the content", () => {
  const nav = readFileSync("app/lib/messages.js", "utf8");
  const skip = nav.indexOf('<a href="#noi-dung" className="skip-link">Bỏ qua menu</a>');
  assert.ok(skip > 0 && skip < nav.indexOf('<nav className="side"'));
  assert.match(nav, /<div id="noi-dung" tabIndex=\{-1\} className="skip-target" \/>\s*<FlowBar/);
  const css = readFileSync("app/globals.css", "utf8");
  assert.match(css, /\.skip-link:focus \{ top: 12px; \}/);
});

test("NC-137-02 wide tables become cards on a phone, keeping table roles and column names", () => {
  const src = readFileSync("app/lib/TableCards.js", "utf8");
  assert.match(src, /^"use client";/);
  assert.match(src, /head\.cells\.length < 5/);
  for (const role of ['"table"', '"rowgroup"', '"row"', '"columnheader"', '"cell"']) assert.ok(src.includes(role), role);
  assert.match(src, /cell\.dataset\.label = labels\[col\]/);
  // Review #292 L1: rows re-rendered by a filter on the same path get labels too.
  assert.match(src, /new MutationObserver\(\(\) => label\(\)\)/);
  assert.match(src, /observe\(main, \{ childList: true, subtree: true \}\)/);
  assert.match(src, /watch\.disconnect\(\)/);
  assert.doesNotMatch(src, /innerHTML|dangerouslySetInnerHTML/); // header text copied as text only
  assert.match(readFileSync("app/lib/messages.js", "utf8"), /<TableCards \/>/);
  const css = readFileSync("app/globals.css", "utf8");
  assert.match(css, /content: attr\(data-label\)/);
  assert.match(css, /main table:not\(\.cards\) \{ display: block; overflow-x: auto; \}/);
  assert.match(css, /@media \(min-width: 641px\) and \(max-width: 900px\) \{ main table\.cards \{ display: block; overflow-x: auto; \} \}/);
});
