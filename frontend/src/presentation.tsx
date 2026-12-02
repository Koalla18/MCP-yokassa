import { useEffect, useRef, type ReactNode } from "react";
import { ArrowUpRight, CircleCheck, CornerDownRight, FileCheck2, SearchX, X } from "lucide-react";
import type { Action, Activity, Case, Evidence, Obligation } from "./model";
import { dispositions, money, severity, statuses, timestamp } from "./model";

export const translated: Record<string, string> = {
  full: "Полная оплата",
  deposit: "Аванс",
  advance: "Аванс",
  balance: "Остаток",
  final: "Остаток",
  installment: "Этап",
  unallocated: "Без распределения",
  history_incomplete: "Неполная история",
  revision_conflict: "Конфликт версий",
  price_confirmation: "Цена требует подтверждения",
  link_conflict: "Конфликт привязки",
  ambiguous: "Неоднозначная связь",
  currency_conflict: "Несовпадение валют",
  refund_review: "Возврат",
  overpayment: "Возможная переплата",
  active_attempt: "Активная попытка оплаты",
  status_mismatch: "Расхождение статусов",
  inactive: "Обязательство неактивно",
  inactive_payment: "Оплата отменённого этапа",
  not_due: "Срок ещё не наступил",
  paid: "Оплачено",
  partial: "Частичная оплата",
  unpaid: "Нет оплаты",
  related_stage_review: "Конфликт смежного этапа",
  approved_revision: "Подтверждённая редакция",
  possible_match: "Возможная связь",
  allocated_payment: "Оплата распределена на этап",
  observed_payment: "Наблюдаемая попытка",
  has_refund: "Возврат по платежу",
  business_record: "Основание",
  related_stage: "Связанный этап",
  snapshot_coverage: "Полнота истории",
  price_request: "Запрос пересмотра цены",
  evidence: "Доказательство",
  has_stage: "Этап обязательства",
  active: "Действует",
  manager: "Менеджер",
  RULES: "Локальные правила",
  CONFIGURED: "Настроено",
  "LIVE MCP": "LIVE MCP",
  "AWAITING SCAN": "Ожидает сверки",
  "TEST SHOP": "Тестовый магазин",
  OFFLINE: "Отключено",
  FIXTURE: "Тестовый источник",
  waiting_for_capture: "Ожидает подтверждения",
  proposed_action: "Предложенное действие",
  evidence_ids: "Источники",
  concise_explanation: "Вывод",
  requires_human_review: "Проверка оператором",
  risk_flags: "Факторы риска",
  confidence_label: "Достоверность",
  missing_information: "Недостающие данные",
  incident_type: "Тип дела",
  candidate_payment_ids: "Кандидаты",
  confirmed_payment_ids: "Распределённые оплаты",
  obligation_id: "Обязательство",
  conflicting_evidence_ids: "Противоречия",
  refund_ids: "Возвраты",
  currency: "Валюта",
  obligation_revision: "Ревизия",
  outstanding_amount_minor: "Остаток в копейках",
  current_obligation_amount_minor: "Согласовано в копейках",
  confirmed_allocated_amount_minor: "Оплачено в копейках",
  canceled: "Отмена",
  succeeded: "Оплата подтверждена",
  pending: "Ожидает оплаты",
  scan: "Сверка",
  imported: "Импорт",
  available: "Доступно",
  connected: "Подключено",
  disconnected: "Отключено",
  unavailable: "Недоступно",
  fixture: "Тестовый источник",
  offline: "Локальный режим",
  not_configured: "Требуется настройка",
};
export const label = (value: string) => translated[value] || value.replaceAll("_", " ");
export function Badge({ value, children }: { value: string; children: ReactNode }) {
  return (
    <span className={"badge tone-" + value}>
      <i />
      {children}
    </span>
  );
}
export function Decision({ item }: { item: Case }) {
  return <Badge value={item.disposition}>{dispositions[item.disposition]}</Badge>;
}
export function Priority({ item }: { item: Case }) {
  return (
    <span className={"priority " + item.severity}>
      <i />
      <i />
      <i />
      {severity[item.severity]}
    </span>
  );
}
export function Empty({ children }: { children: ReactNode }) {
  return (
    <div className="empty">
      <SearchX size={23} />
      <p>{children}</p>
    </div>
  );
}
export function Modal({
  title,
  children,
  onClose,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    const dialog = ref.current!;
    const focused = document.activeElement as HTMLElement | null;
    dialog.showModal();
    const cancel = (event: Event) => {
      event.preventDefault();
      closeRef.current();
    };
    dialog.addEventListener("cancel", cancel);
    return () => {
      dialog.removeEventListener("cancel", cancel);
      dialog.close();
      focused?.focus();
    };
  }, []);
  return (
    <dialog ref={ref} className="dialog" aria-label={title}>
      <div className="panel-head">
        <h2>{title}</h2>
        <button className="icon-btn" onClick={onClose} aria-label="Закрыть">
          <X size={18} />
        </button>
      </div>
      {children}
    </dialog>
  );
}
export function Ledger({ labels, values }: { labels: string[]; values: string[] }) {
  return (
    <div className="truth">
      {labels.map((text, i) => (
        <div key={text}>
          <span>{text}</span>
          <b>{values[i]}</b>
        </div>
      ))}
    </div>
  );
}
export function EvidenceGraph({
  record,
  evidence,
}: {
  record: Case | Obligation;
  evidence: Evidence[];
}) {
  return (
    <section className="panel">
      <div className="panel-head">
        <div>
          <h2>Граф договорённости</h2>
          <small>Связи обязательства с исходными данными</small>
        </div>
        <span className="count">{evidence.length}</span>
      </div>
      <div className="graph">
        <div className="graph-origin">
          <FileCheck2 size={19} />
          <div>
            <b>{record.entity_id}</b>
            <small>
              {label(record.stage)} · версия {record.revision}
            </small>
          </div>
        </div>
        {evidence.length ? (
          <ol>
            {evidence.map((e, i) => {
              const edge = record.graph?.edges.find((edge) => edge.target === e.id);
              const text = e.detail.replace(
                /(\d+) мин\. ед\. ([A-Z]{3})/g,
                (_, value: string, currency: string) => money(Number(value), currency),
              );
              return (
                <li key={e.id + i}>
                  <CornerDownRight size={16} />
                  <div>
                    {edge && (
                      <small>
                        {label(edge.relation)}
                        {edge.relation === "has_refund" ? " · " + edge.source : ""}
                      </small>
                    )}
                    <span>{e.label}</span>
                    <p>{text}</p>
                    <code>{e.id}</code>
                  </div>
                </li>
              );
            })}
          </ol>
        ) : (
          <small>Сервер пока не передал связанные доказательства.</small>
        )}
      </div>
    </section>
  );
}
export function ActivityList({ rows, compact = false }: { rows: Activity[]; compact?: boolean }) {
  if (!rows.length) return <Empty>В журнале пока нет событий.</Empty>;
  return (
    <ol className={"activity-list" + (compact ? " compact" : "")}>
      {rows.map((row, i) => (
        <li key={row.id}>
          <span className="activity-icon">
            {i === 0 ? <CircleCheck size={16} /> : <ArrowUpRight size={15} />}
          </span>
          <div>
            <small>
              <time dateTime={row.at}>{timestamp(row.at)}</time>
            </small>
            <p>{row.message}</p>
            {!compact && (
              <code>
                {label(row.kind)} · {row.id}
              </code>
            )}
          </div>
        </li>
      ))}
    </ol>
  );
}
export function ActionStatus({ action }: { action: Action }) {
  return <Badge value={action.status}>{statuses[action.status] || label(action.status)}</Badge>;
}
