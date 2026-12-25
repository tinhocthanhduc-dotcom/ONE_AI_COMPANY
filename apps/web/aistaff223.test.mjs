import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DEPARTMENTS, OPS } from "./app/lib/aistaff.mjs";

test("NC-223-W1 the four internal departments can be switched on; research and service cannot", () => {
  const send = (d) => { const f = new FormData(); f.set("department", d); f.set("enabled", "1"); return OPS.department(f); };
  for (const d of ["strategy", "product", "engineering", "auditor"]) {
    assert.ok(DEPARTMENTS.includes(d));
    assert.deepEqual(send(d), ["/org/agent-staff/departments", { department: d, enabled: true }, "ai_on_work"]);
  }
  for (const d of ["research", "service", "owner"]) assert.equal(send(d), null);
});

test("NC-223-W2 the page says these departments only do internal work given to them", () => {
  assert.match(readFileSync("app/ai-staff/page.js", "utf8"), /d\.work_only \?[\s\S]{0,120}Chỉ làm Việc nội bộ/);
});
