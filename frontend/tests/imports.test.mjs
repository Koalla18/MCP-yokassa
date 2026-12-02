import { test } from "node:test";
import assert from "node:assert/strict";
import { guessMapping, mappedRows, parseCSV, validateImport } from "../src/imports.ts";
const text =
  'entity_id;Название;stage;Согласованная сумма;currency;due_at;revision;secret\nX-5;"Аренда; зал";full;6900,12;RUB;2026-12-01T00:00:00Z;1;не передавать';
test("CSV maps localized headers and quoted delimiters into exact minor units; ignores unrelated columns", () => {
  const table = parseCSV(text);
  const rows = mappedRows(table, guessMapping(table.headers), "major", false);
  assert.deepEqual(rows, [
    {
      entity_id: "X-5",
      title: "Аренда; зал",
      stage: "full",
      amount_minor: 690012,
      currency: "RUB",
      due_at: "2026-12-01T00:00:00Z",
      revision: 1,
    },
  ]);
});
test("rejects repeated mapping and fractional minor units; requires historical limit for test shop", () => {
  const t = parseCSV(text),
    m = guessMapping(t.headers);
  assert.throws(() => mappedRows(t, { ...m, due_at: m.currency }, "major", false), /несколькими/);
  assert.throws(() => mappedRows(t, m, "minor", false), /Проверьте/);
  assert.throws(() => mappedRows(t, m, "major", true), /Первое возможное/);
});
test("rejects duplicates and dates without timezone before review", () => {
  const t = parseCSV(text),
    [r] = mappedRows(t, guessMapping(t.headers), "major", false);
  assert.throws(() => validateImport([r, r], false), /повторяются/);
  assert.throws(() => validateImport([{ ...r, due_at: "2026-12-02" }], false), /срок/);
  assert.throws(() => parseCSV("id;id\n1;2"), /уникальное/);
});
