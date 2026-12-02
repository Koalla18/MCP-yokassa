import test from "node:test";
import assert from "node:assert/strict";
import { casePatterns, emptyScenario, evidenceExport, scenarioResult } from "../src/analytics.ts";
const sample = {
  volume: "10",
  manual: "15",
  assisted: "3",
  rate: "600",
  model: "200",
  subscription: "300",
  support: "100",
};
test("ROI uses only provided assumptions, keeps monetary arithmetic in minor units and excludes revenue", () => {
  assert.equal(scenarioResult(emptyScenario()), null);
  assert.deepEqual(scenarioResult(sample), {
    minuteHundredths: 12000,
    laborMinor: 120000,
    costMinor: 60000,
    netMinor: 60000,
    roiBps: 10000,
  });
  assert.equal(
    scenarioResult({ ...sample, model: "0", subscription: "0", support: "0" }).roiBps,
    null,
  );
  assert.equal(scenarioResult({ ...sample, assisted: "20" }).netMinor, -110000);
  assert.equal(
    scenarioResult({ ...sample, volume: "1", manual: "0,30", assisted: "0", rate: "1" }).laborMinor,
    1,
  );
  assert.throws(() => scenarioResult({ ...sample, volume: "1.2" }));
  assert.throws(() =>
    scenarioResult({
      ...sample,
      volume: "999999999999",
      manual: "99999999999",
      rate: "999999999999",
    }),
  );
});
test("open patterns count only actual supplied rows and sort by frequency", () => {
  assert.deepEqual(
    casePatterns([{ kind: "overpayment" }, { kind: "partial" }, { kind: "overpayment" }]),
    [
      ["overpayment", 2],
      ["partial", 1],
    ],
  );
});
test("download is an allowlisted evidence projection with local aliases and no free text, credentials, links or external identifiers", () => {
  const secret = "customer-secret-marker",
    row = {
      id: secret,
      entity_id: secret,
      title: secret,
      explanation: secret,
      stage: secret,
      kind: "overpayment",
      severity: "high",
      disposition: "review",
      revision: 2,
      currency: "RUB",
      due_minor: 500,
      paid_minor: 1000,
      balance_minor: 0,
      overpaid_minor: 500,
      evidence: [{ id: secret, label: secret, detail: secret }],
      graph: {
        nodes: [
          { id: secret, type: "stage", label: secret },
          { id: "payment:" + secret, type: "payment", detail: secret },
        ],
        edges: [
          { source: secret, target: "payment:" + secret, relation: "allocated_payment" },
          { source: secret, target: "missing", relation: secret },
        ],
      },
    };
  const data = {
    mode: "FIXTURE",
    as_of: "2026-12-02T12:00:00Z",
    csrf_token: secret,
    actions: [{ confirmation_url: "https://example.test/" + secret }],
    investigations: [secret],
    payments: [
      { id: secret, status: "succeeded", amount_minor: 500, currency: "RUB" },
      { id: "unrelated", status: "pending", amount_minor: 222, currency: "RUB" },
    ],
  };
  const r = evidenceExport(data, row, new Date("2026-12-02T12:10:00Z"));
  assert.equal(JSON.stringify(r).includes(secret), false);
  assert.deepEqual(r.graph.edges, [{ source: "N1", target: "N2", relation: "allocated_payment" }]);
  assert.deepEqual(r.payments, [
    { node: "N2", status: "succeeded", amount_minor: 500, currency: "RUB" },
  ]);
});
