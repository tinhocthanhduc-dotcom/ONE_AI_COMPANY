import { test } from "node:test";
import assert from "node:assert/strict";
import { gscProperty, gscSource } from "./app/lib/forms.mjs";
import { searchNotes } from "./app/lib/report.mjs";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-047-W1 Search Console property and source form", () => {
  assert.equal(gscProperty(" https://Shop.Example.com "), "https://shop.example.com/");
  assert.equal(gscProperty("sc-domain:Example.vn"), "sc-domain:example.vn");
  for (const bad of ["ftp://x.com/", "https://x.com:8443/", "https://10.0.0.1/", "sc-domain:localhost", "https://x.com/?q=1", "example.com", ""]) {
    assert.equal(gscProperty(bad), null, bad);
  }
  assert.deepEqual(gscSource(form({ name: "Search Console", property: "https://shop.example.com" })),
    { kind: "gsc", entity: "search_terms", name: "Search Console", source_ref: "https://shop.example.com/" });
  assert.equal(gscSource(form({ name: "", property: "https://shop.example.com" })), null);
});

test("NC-047-W2 report shows the code-computed opportunities", () => {
  const notes = searchNotes({ from: "2026-11-09", to: "2026-12-06", opportunities: [{ query: "mực in", impressions: 500, clicks: 3, position: 8.4 }], top_queries: [] });
  assert.equal(notes.length, 1);
  assert.match(notes[0], /"mực in" \(hiển thị 500, nhấp 3, vị trí 8\.4\)/);
  assert.deepEqual(searchNotes(null), []);
});
