export type Disposition = "collect" | "review" | "observe" | "clear";
export interface Evidence {
  id: string;
  label: string;
  detail: string;
}
export interface IntentGraph {
  nodes: { id: string; type: string; label: string; detail?: string }[];
  edges: { source: string; target: string; relation: string }[];
}
export interface Payment {
  id: string;
  entity_id?: string | null;
  stage?: string | null;
  status: string;
  amount_minor: number;
  currency: string;
}
export interface Obligation {
  graph?: IntentGraph;
  kind?: string;
  disposition?: Disposition;
  balance_minor?: number;
  overpaid_minor?: number;
  observed_minor?: number;
  id: string;
  entity_id: string;
  title: string;
  stage: string;
  currency: string;
  due_minor: number;
  paid_minor: number;
  revision: number;
  evidence?: Evidence[];
}
export interface Case extends Obligation {
  kind: string;
  disposition: Disposition;
  severity: "high" | "medium" | "low";
  explanation: string;
  balance_minor: number;
  evidence: Evidence[];
}
export interface Action {
  id: string;
  case_id: string;
  amount_minor: number;
  currency: string;
  status: string;
  provider_id?: string | null;
  confirmation_url?: string;
}
export function confirmationURL(action: Action, source: string) {
  if (source !== "LIVE MCP" || action.status !== "pending" || !action.confirmation_url) return null;
  try {
    const url = new URL(action.confirmation_url);
    return url.protocol === "https:" &&
      ["yookassa.ru", "yoomoney.ru"].includes(url.host) &&
      !url.username &&
      !url.password
      ? url.href
      : null;
  } catch {
    return null;
  }
}
export interface Policy {
  mode: string;
  limit_minor: number;
  currency: string;
  version: number;
  monitor_interval_seconds: number;
}
export interface Activity {
  id: string;
  at: string;
  kind: string;
  message: string;
}
export interface Workspace {
  profiles: { id: string; name: string }[];
  profile: string;
  mode: string;
  csrf_token: string;
  cases: Case[];
  obligations: Obligation[];
  actions: Action[];
  activity: Activity[];
  payments?: Payment[];
  scanned_at?: string;
  as_of?: string;
  metrics: {
    exposure_minor: number;
    recoverable_minor: number;
    recovered_minor: number;
    currency: string;
    prevented_count?: number;
    recovered_count?: number;
    model_cost?: number | null;
    model_cost_microusd?: number | null;
    model_cost_by_currency?: Record<string, number | null>;
    model_runs?: number;
  };
  policy: Policy;
  integrations: { name: string; status: string; detail: string }[];
  investigations?: {
    case_id: string;
    mode: string;
    investigation: unknown;
    trace: unknown;
    usage: unknown;
    at: string;
  }[];
}
export const dispositions: Record<Disposition, string> = {
  collect: "К согласованию",
  review: "Ручная проверка",
  observe: "Наблюдение",
  clear: "Сверено",
};
export const statuses: Record<string, string> = {
  approved: "Согласовано",
  executing: "Исполняется",
  uncertain: "Исход неясен",
  pending: "Ожидает оплаты",
  succeeded: "Оплата подтверждена",
  canceled: "Отменено",
  expired: "Согласование истекло",
  rejected: "Отклонено",
};
export const modes: Record<string, string> = {
  assisted: "С согласованием",
  shadow: "Теневой режим",
  monitor: "Наблюдение",
};
export const severity = { high: "Высокий", medium: "Средний", low: "Низкий" };
export function money(minor: number, currency: string): string {
  return new Intl.NumberFormat("ru-RU", {
    style: "currency",
    currency,
    minimumFractionDigits: minor % 100 ? 2 : 0,
    maximumFractionDigits: 2,
  }).format(minor / 100);
}
export function timestamp(value?: string): string {
  if (!value) return "Ещё не запускалась";
  const date = new Date(value);
  return Number.isFinite(date.getTime())
    ? date.toLocaleString("ru-RU", {
        day: "2-digit",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
      })
    : "Время неизвестно";
}
export type Filter = Disposition | "all";
export function filterCases(
  cases: Case[],
  query: string,
  disposition: Filter,
  priority: string,
  order: string,
  kind = "",
) {
  const term = query.trim().toLocaleLowerCase("ru");
  const ranks = { high: 0, medium: 1, low: 2 };
  return cases
    .filter(
      (c) =>
        (disposition === "all" || c.disposition === disposition) &&
        (!priority || c.severity === priority) &&
        (!kind || c.kind === kind) &&
        [c.entity_id, c.title, c.kind, c.stage, c.id, c.explanation]
          .join(" ")
          .toLocaleLowerCase("ru")
          .includes(term),
    )
    .sort((a, b) =>
      order === "amount"
        ? a.currency.localeCompare(b.currency) ||
          Math.abs(b.balance_minor) - Math.abs(a.balance_minor)
        : ranks[a.severity] - ranks[b.severity] || a.id.localeCompare(b.id, "ru"),
    );
}
export function parsedMinor(value: string): number | null {
  const match = value
    .trim()
    .replace(",", ".")
    .match(/^(\d+)(?:\.(\d{1,2}))?$/);
  if (!match) return null;
  const amount = Number(match[1]) * 100 + Number((match[2] || "").padEnd(2, "0"));
  return Number.isSafeInteger(amount) ? amount : null;
}
export function actionCapabilities(action: Action, mode: string) {
  return {
    execute: action.status === "approved",
    reject: action.status === "approved",
    verify: ["executing", "pending", "uncertain"].includes(action.status),
    settle: mode === "FIXTURE" && action.status === "pending",
  };
}
export function graphEvidence(record: Case | Obligation, cases: Case[]): Evidence[] {
  if (record.evidence?.length) return record.evidence;
  const related = cases.filter((c) => c.entity_id === record.entity_id && c.stage === record.stage);
  return Array.from(new Map(related.flatMap((c) => c.evidence).map((e) => [e.id, e])).values());
}
export function environmentLabel(mode: string) {
  return (
    (
      {
        FIXTURE: "Тестовые данные",
        REPLAY: "Запись наблюдений",
        "LIVE MCP": "Тестовый магазин · LIVE MCP",
      } as Record<string, string>
    )[mode] || mode
  );
}
