import { test } from "node:test";
import assert from "node:assert/strict";
import { postgresSource, POSTGRES_ENTITIES } from "./app/lib/forms.mjs";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

const GOOD = { name: "Sản phẩm (database)", entity: "products", host: " ThanhDuc-DB-1 ", port: "5432", database: "thanhduc", role: "one_reader", password: "Pass-word#2026" };

test("NC-067-W1 PostgreSQL read-only source form", () => {
  assert.deepEqual(postgresSource(form(GOOD)), {
    kind: "postgres_ro", entity: "products", name: "Sản phẩm (database)",
    config: { host: "thanhduc-db-1", port: 5432, database: "thanhduc" }, secret: "one_reader:Pass-word#2026",
  });
  assert.deepEqual(Object.keys(POSTGRES_ENTITIES), ["products", "customers", "orders", "order_lines", "inventory", "receivables", "quotes"]);
  for (const bad of [{ entity: "search_terms" }, { entity: "reviews" }, { host: "db" }, { host: "localhost" }, { host: "a/b" }, { host: "" },
    { port: "0" }, { port: "70000" }, { port: "5432x" }, { database: "x; drop" }, { database: "" }, { role: "Bad-Role" },
    { role: "" }, { password: "short" }, { password: "has space 12345" }, { name: "" }]) {
    assert.equal(postgresSource(form({ ...GOOD, ...bad })), null, JSON.stringify(bad));
  }
});
