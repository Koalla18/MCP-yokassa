import test from "node:test";
import assert from "node:assert/strict";
import {
  filterCases,
  parsedMinor,
  actionCapabilities,
  graphEvidence,
  money,
  obligationBalanceLabel,
} from "../src/model.ts";
test("filters, searches and sorts case copies without modifying server data", () => {
  const records = [
    {
      id: "2",
      severity: "low",
      entity_id: "A",
      stage: "",
      kind: "over",
      title: "Заказ",
      disposition: "review",
      balance_minor: -100,
      currency: "RUB",
    },
    {
      id: "1",
      severity: "high",
      entity_id: "B",
      stage: "",
      kind: "collect",
      title: "Студия",
      disposition: "collect",
      balance_minor: 6400,
      currency: "RUB",
    },
  ];
  assert.equal(filterCases(records, "СТУД", "all", "", "priority")[0].id, "1");
  assert.equal(filterCases(records, "", "review", "", "amount", "over").length, 1);
  assert.equal(filterCases(records, "", "all", "", "priority")[0].id, "1");
  assert.equal(records[0].id, "2");
});
test("minor units parse exactly and preserve kopeks in finance displays", () => {
  assert.equal(parsedMinor("6900,01"), 690001);
  assert.equal(parsedMinor("0"), 0);
  for (const v of ["1.001", "-3", "1e4", "999999999999999999"]) assert.equal(parsedMinor(v), null);
  assert.match(money(699903, "RUB"), /999,03/);
});
test("buyer simulation requires pending fixture and uncertain action can only be verified", () => {
  assert.equal(actionCapabilities({ status: "pending" }, "LIVE").settle, false);
  assert.equal(actionCapabilities({ status: "pending" }, "FIXTURE").settle, true);
  assert.deepEqual(actionCapabilities({ status: "uncertain" }, "FIXTURE"), {
    execute: false,
    reject: false,
    verify: true,
    settle: false,
  });
  const serverCaps = { execute: false, reject: false, verify: false, settle: false };
  assert.deepEqual(
    actionCapabilities({ status: "pending", capabilities: serverCaps }, "FIXTURE"),
    serverCaps,
  );
});
test("overpaid obligations render positive overpayment instead of negative balance", () => {
  const overpaidText = obligationBalanceLabel({
    due_minor: 510000,
    paid_minor: 1020000,
    balance_minor: 0,
    overpaid_minor: 510000,
    currency: "RUB",
  });
  assert.match(overpaidText, /^Переплата /);
  assert.doesNotMatch(overpaidText, /-/);
  const dueText = obligationBalanceLabel({
    due_minor: 690000,
    paid_minor: 200000,
    balance_minor: 490000,
    overpaid_minor: 0,
    currency: "RUB",
  });
  assert.match(dueText, /4\s*900/);
});
test("graph does not attach evidence from different stages of the same entity", () => {
  const c = (stage) => ({
    entity_id: "X",
    stage,
    evidence: [{ id: stage, label: stage, detail: "" }],
  });
  assert.deepEqual(
    graphEvidence({ entity_id: "X", stage: "balance" }, [c("advance"), c("balance")]).map(
      (e) => e.id,
    ),
    ["balance"],
  );
});

test("payment links require live test mode, a pending action and an approved HTTPS origin", async () => {
  const { confirmationURL } = await import("../src/model.ts");
  const a = { status: "pending", confirmation_url: "https://yookassa.ru/confirm/demo" };
  assert.equal(confirmationURL(a, "LIVE MCP"), a.confirmation_url);
  for (const link of [
    "javascript:alert(1)",
    "https://yookassa.ru.invalid.example/",
    "https://user:pass@yookassa.ru/demo",
    "http://yookassa.ru/demo",
  ]) {
    assert.equal(confirmationURL({ ...a, confirmation_url: link }, "LIVE MCP"), null);
  }
  assert.equal(confirmationURL(a, "FIXTURE"), null);
  assert.equal(confirmationURL({ ...a, status: "succeeded" }, "LIVE MCP"), null);
});
