import { parsedMinor, type Case, type Workspace } from "./model.ts";
export const assumptions = {
  volume: "Расследований за месяц",
  manual: "Ручное время на дело, мин",
  assisted: "Время с агентом на дело, мин",
  rate: "Час сотрудника, ₽",
  model: "Модель за месяц, ₽",
  subscription: "Подписка за месяц, ₽",
  support: "Сопровождение за месяц, ₽",
} as const;
export type Scenario = Record<keyof typeof assumptions, string>;
export function emptyScenario(): Scenario {
  return {
    volume: "",
    manual: "",
    assisted: "",
    rate: "",
    model: "",
    subscription: "",
    support: "",
  };
}
const signedRound = (n: bigint, d: bigint) => (n < 0n ? -((-n + d / 2n) / d) : (n + d / 2n) / d);
function safe(value: bigint) {
  const numeric = Number(value);
  if (!Number.isSafeInteger(numeric))
    throw Error("Результат превышает точность денежных сумм интерфейса.");
  return numeric;
}
export function scenarioResult(s: Scenario) {
  if (Object.values(s).some((v) => !v.trim())) return null;
  if (!/^\d{1,12}$/.test(s.volume.trim()))
    throw Error("Введите целое неотрицательное количество расследований.");
  const volume = BigInt(s.volume.trim());
  const read = (key: Exclude<keyof Scenario, "volume">) => {
    const amount = parsedMinor(s[key]);
    if (amount === null)
      throw Error(
        "Проверьте поле «" +
          assumptions[key] +
          "». Допускаются неотрицательные значения с двумя знаками после запятой.",
      );
    return BigInt(amount);
  };
  // Times are hundredths of a minute, salaries and costs are minor RUB units.
  const minuteHundredths = (read("manual") - read("assisted")) * volume;
  const labor = signedRound(minuteHundredths * read("rate"), 6000n);
  const cost = read("model") + read("subscription") + read("support"),
    net = labor - cost;
  return {
    minuteHundredths: safe(minuteHundredths),
    laborMinor: safe(labor),
    costMinor: safe(cost),
    netMinor: safe(net),
    roiBps: cost === 0n ? null : safe(signedRound(net * 10000n, cost)),
  };
}
export function casePatterns(cases: Case[]) {
  const counts = new Map<string, number>();
  for (const c of cases) counts.set(c.kind, (counts.get(c.kind) || 0) + 1);
  return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
}
const nodeTypes = [
  "entity",
  "incident",
  "stage",
  "estimate",
  "payment",
  "refund",
  "candidate",
  "obligation",
  "related",
  "coverage",
  "price-review",
];
const validated = (name: unknown, known: readonly string[], fallback = "unknown") =>
  typeof name === "string" && known.includes(name) ? name : fallback;
const caseKinds = [
  "history_incomplete",
  "revision_conflict",
  "price_confirmation",
  "link_conflict",
  "ambiguous",
  "currency_conflict",
  "refund_review",
  "overpayment",
  "active_attempt",
  "status_mismatch",
  "inactive",
  "inactive_payment",
  "not_due",
  "paid",
  "partial",
  "unpaid",
  "unallocated",
  "related_stage_review",
];
const relations = [
  "has_stage",
  "allocated_payment",
  "observed_payment",
  "has_refund",
  "approved_revision",
  "possible_match",
  "business_record",
  "related_stage",
  "snapshot_coverage",
  "price_request",
  "evidence",
];
const amount = (n: unknown) => (typeof n === "number" && Number.isSafeInteger(n) ? n : null);
const currency = (s: string) => validated(s, ["RUB", "EUR", "USD"]);
function safeDate(value?: string) {
  if (!value) return null;
  const d = new Date(value);
  return Number.isFinite(d.getTime()) ? d.toISOString() : null;
}
export function evidenceExport(data: Workspace, record: Case, at = new Date()) {
  const graph = record.graph || { nodes: [], edges: [] };
  // Identifiers and free text may contain customer information. All exported references are local aliases.
  const aliases = new Map(graph.nodes.map((n, i) => [n.id, "N" + (i + 1)]));
  const nodes = graph.nodes.map((n) => ({
    ref: aliases.get(n.id),
    type: validated(n.type, nodeTypes),
  }));
  const edges = graph.edges
    .filter((e) => aliases.has(e.source) && aliases.has(e.target))
    .map((e) => ({
      source: aliases.get(e.source),
      target: aliases.get(e.target),
      relation: validated(e.relation, relations),
    }));
  const observed = (data.payments || [])
    .filter((p) => aliases.has("payment:" + p.id))
    .map((p) => ({
      node: aliases.get("payment:" + p.id),
      status: validated(p.status, ["succeeded", "pending", "canceled", "waiting_for_capture"]),
      amount_minor: amount(p.amount_minor),
      currency: currency(p.currency),
    }));
  return {
    schema_version: 1,
    source: validated(data.mode, ["FIXTURE", "REPLAY", "LIVE MCP"]),
    snapshot_at: safeDate(data.as_of),
    exported_at: at.toISOString(),
    case: {
      kind: validated(record.kind, caseKinds),
      disposition: validated(record.disposition, ["collect", "review", "observe", "clear"]),
      severity: validated(record.severity, ["low", "medium", "high"]),
      revision: amount(record.revision),
      currency: currency(record.currency),
      due_minor: amount(record.due_minor),
      paid_minor: amount(record.paid_minor),
      balance_minor: amount(record.balance_minor),
      overpaid_minor: amount(record.overpaid_minor),
      observed_minor: amount(record.observed_minor),
    },
    graph: { nodes, edges },
    payments: observed,
  };
}
export function downloadEvidence(data: Workspace, record: Case) {
  const report = evidenceExport(data, record);
  const file = new Blob([JSON.stringify(report, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(file);
  const a = document.createElement("a");
  a.href = url;
  a.download = "paymentops-evidence-" + report.exported_at.replace(/[:.]/g, "-") + ".json";
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
