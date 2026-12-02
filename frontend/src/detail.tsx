import { useState } from "react";
import { downloadEvidence } from "./analytics";
import {
  ArrowRight,
  Check,
  CheckCheck,
  FileSearch,
  Fingerprint,
  LockKeyhole,
  RefreshCw,
} from "lucide-react";
import {
  actionCapabilities,
  confirmationURL,
  graphEvidence,
  money,
  timestamp,
  type Action,
  type Case,
  type Obligation,
  type Workspace,
} from "./model";
import {
  ActionStatus,
  Decision,
  Empty,
  EvidenceGraph,
  Ledger,
  Modal,
  Priority,
  label,
} from "./presentation";
export type Command = (path: string, body?: object, notice?: string) => Promise<boolean>;
export function ActionRow({
  a,
  data,
  run,
  busy,
}: {
  a: Action;
  data: Workspace;
  run: Command;
  busy: boolean;
}) {
  const cap = actionCapabilities(a, data.mode),
    path = "actions/" + encodeURIComponent(a.id) + "/",
    payURL = confirmationURL(a, data.mode);
  const commands = [
    {
      on: cap.execute,
      label: "Исполнить согласование",
      verb: "execute",
      notice: "Запрос исполнения обработан",
    },
    {
      on: cap.verify,
      label: "Проверить у источника",
      verb: "verify",
      notice: "Статус независимо проверен",
    },
    {
      on: cap.settle,
      label: "Смоделировать оплату покупателем",
      verb: "fixture-settle",
      notice: "Тестовый покупатель оплатил. Перечитайте статус у источника.",
    },
    {
      on: cap.reject,
      label: "Отозвать согласование",
      verb: "reject",
      notice: "Согласование отозвано",
    },
  ];
  return (
    <article className="action-row">
      <div>
        <div className="action-info">
          <b>{money(a.amount_minor, a.currency)}</b>
          <ActionStatus action={a} />
        </div>
        <small>
          Действие <code>{a.id}</code>
        </small>
        {a.provider_id && (
          <small>
            Платёж <code>{a.provider_id}</code>
          </small>
        )}
      </div>
      <div className="button-group">
        {payURL && (
          <a
            className="secondary-btn small"
            href={payURL}
            target="_blank"
            rel="noopener noreferrer"
          >
            Перейти к тестовой оплате
          </a>
        )}
        {commands
          .filter((c) => c.on)
          .map((c) => (
            <button
              disabled={busy}
              key={c.verb}
              className={c.verb === "execute" ? "primary small" : "secondary-btn small"}
              onClick={() => run(path + c.verb, {}, c.notice)}
            >
              {c.verb === "verify" && <RefreshCw size={13} />} {c.label}
            </button>
          ))}
      </div>
    </article>
  );
}
function entries(value: unknown): [string, unknown][] {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? Object.entries(value)
    : [];
}
function DetailsValue({ value }: { value: unknown }) {
  if (Array.isArray(value))
    return (
      <ul>
        {value.map((v, i) => (
          <li key={i}>
            <DetailsValue value={v} />
          </li>
        ))}
      </ul>
    );
  if (typeof value === "object" && value)
    return (
      <dl className="result-rows">
        {entries(value).map(([k, v]) => (
          <div key={k}>
            <dt>{label(k)}</dt>
            <dd>
              <DetailsValue value={v} />
            </dd>
          </div>
        ))}
      </dl>
    );
  return <>{String(value ?? "—")}</>;
}
export function CaseDetail({
  data,
  record,
  run,
  busy,
}: {
  data: Workspace;
  record: Case;
  run: Command;
  busy: boolean;
}) {
  const [confirm, setConfirm] = useState(false);
  const actions = data.actions.filter((a) => a.case_id === record.id);
  const investigations = (data.investigations ?? [])
    .filter((i) => i.case_id === record.id)
    .sort((a, b) => b.at.localeCompare(a.at));
  const evidence = graphEvidence(record, data.cases);
  const fallbackActionable =
    record.disposition === "collect" &&
    record.balance_minor > 0 &&
    data.policy.mode === "assisted" &&
    data.policy.currency === record.currency &&
    record.balance_minor <= data.policy.limit_minor &&
    !actions.some((a) =>
      ["approved", "executing", "pending", "uncertain", "succeeded"].includes(a.status),
    );
  const actionable = record.capabilities ? record.capabilities.can_approve : fallbackActionable;
  const blockedReason = record.capabilities?.reason;
  const path = "cases/" + encodeURIComponent(record.id) + "/";
  return (
    <div className="stack">
      <div className="case-tags">
        <button className="secondary-btn" onClick={() => downloadEvidence(data, record)}>
          Экспорт доказательств
        </button>
        <Decision item={record} />
        <Priority item={record} />
        <code>
          {record.entity_id} / {label(record.stage)} / версия {record.revision}
        </code>
      </div>
      <Ledger
        labels={
          record.kind === "unallocated"
            ? ["Поступление", "Распределено", "Коммерческое основание"]
            : [
                "Согласовано",
                "Подтверждённо оплачено",
                record.overpaid_minor ? "Возможная переплата" : "Остаток обязательства",
              ]
        }
        values={
          record.kind === "unallocated"
            ? [
                money(record.observed_minor ?? 0, record.currency),
                money(record.paid_minor, record.currency),
                "Не найдено",
              ]
            : [
                record.due_minor,
                record.paid_minor,
                record.overpaid_minor || record.balance_minor,
              ].map((v) => money(v, record.currency))
        }
      />
      <div className="detail-columns">
        <EvidenceGraph record={record} evidence={evidence} />
        <div className="stack">
          <section className="panel">
            <div className="panel-head">
              <h2>Решение по делу</h2>
              <Fingerprint size={18} />
            </div>
            <div className="panel-pad">
              <p>{record.explanation}</p>
              <div className="rule-line">
                <LockKeyhole size={15} />
                <span>
                  {actionable
                    ? "Политика допускает согласование точной суммы."
                    : blockedReason
                      ? blockedReason
                      : record.disposition === "clear"
                        ? "Обязательство сверено."
                        : "Выставление доступно только при положительном решении сервера и действующей политике."}
                </span>
              </div>
              {actionable && (
                <button className="primary" disabled={busy} onClick={() => setConfirm(true)}>
                  <Check size={16} />
                  Согласовать действие
                </button>
              )}
              <button
                className="secondary-btn"
                disabled={busy}
                onClick={() => run(path + "investigate", {}, "Расследование завершено")}
              >
                <FileSearch size={15} /> Расследовать
              </button>
            </div>
          </section>
          {investigations[0] && (
            <section className="panel">
              <div className="panel-head">
                <h2>Расследование</h2>
              </div>
              <div className="panel-pad result">
                <small>
                  {investigations[0].mode} · {timestamp(investigations[0].at)}
                </small>
                <DetailsValue value={investigations[0].investigation} />
                <details>
                  <summary>Вызовы и затраты</summary>
                  <DetailsValue value={investigations[0].trace} />
                  <DetailsValue value={investigations[0].usage} />
                </details>
              </div>
            </section>
          )}
        </div>
      </div>
      {!!actions.length && (
        <section className="panel">
          <div className="panel-head">
            <h2>Исполнение и наблюдение</h2>
          </div>
          {actions.map((a) => (
            <ActionRow key={a.id} a={a} data={data} run={run} busy={busy} />
          ))}
        </section>
      )}
      {confirm && (
        <Modal title="Согласование действия" onClose={() => setConfirm(false)}>
          <div className="panel-pad">
            <p>
              Вы разрешаете однократное создание платежа на{" "}
              <strong>{money(record.balance_minor, record.currency)}</strong> по этому этапу{" "}
              {data.mode === "LIVE MCP"
                ? "в подключённом тестовом магазине ЮKassa"
                : "в синтетическом платёжном реестре"}
              .
            </p>
            <dl className="receipt">
              {[
                ["Профиль", data.profiles.find((p) => p.id === data.profile)?.name],
                ["Обязательство", record.entity_id],
                ["Этап", label(record.stage)],
                ["Ревизия", record.revision],
                ["Источник", data.mode],
                ["Валюта", record.currency],
              ].map(([k, v]) => (
                <div key={k}>
                  <dt>{k}</dt>
                  <dd>{v}</dd>
                </div>
              ))}
            </dl>
            <div className="button-group">
              <button
                className="primary"
                disabled={busy}
                onClick={async () => {
                  if (
                    await run(
                      path + "approve",
                      {
                        revision: record.revision,
                        amount_minor: record.balance_minor,
                        currency: record.currency,
                      },
                      "Согласование зарегистрировано",
                    )
                  )
                    setConfirm(false);
                }}
              >
                <CheckCheck size={16} />
                Подтвердить {money(record.balance_minor, record.currency)}
              </button>
              <button className="secondary-btn" onClick={() => setConfirm(false)}>
                Отмена
              </button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}
export function ObligationDetail({
  record,
  data,
  select,
  selectStage,
}: {
  record: Obligation;
  data: Workspace;
  select: (c: Case) => void;
  selectStage: (o: Obligation) => void;
}) {
  const related = data.cases.filter(
    (c) => c.entity_id === record.entity_id && c.stage === record.stage,
  );
  const siblings = data.obligations.filter((o) => o.entity_id === record.entity_id);
  const overpaid = record.overpaid_minor ?? Math.max(0, record.paid_minor - record.due_minor);
  const outstanding = record.balance_minor ?? Math.max(0, record.due_minor - record.paid_minor);
  return (
    <div className="stack">
      <Ledger
        labels={[
          "Согласовано",
          "Подтверждённо оплачено",
          overpaid > 0 ? "Возможная переплата" : "Остаток обязательства",
        ]}
        values={[record.due_minor, record.paid_minor, overpaid > 0 ? overpaid : outstanding].map(
          (v) => money(v, record.currency),
        )}
      />
      {siblings.length > 1 && (
        <section className="panel">
          <div className="panel-head">
            <h2>Этапы обязательства</h2>
          </div>
          {siblings.map((o) => (
            <button className="list-link" key={o.id} onClick={() => selectStage(o)}>
              <span>
                {label(o.stage)}
                {record.id === o.id ? " · выбран" : ""}
              </span>
              <b>{money(o.paid_minor, o.currency)}</b>
              <small>{o.kind ? label(o.kind) : ""}</small>
              <ArrowRight size={14} />
            </button>
          ))}
        </section>
      )}
      <EvidenceGraph record={record} evidence={graphEvidence(record, data.cases)} />
      <section className="panel">
        <div className="panel-head">
          <h2>Решения по этапу</h2>
        </div>
        {related.length ? (
          related.map((c) => (
            <button className="list-link" key={c.id} onClick={() => select(c)}>
              <span>{c.title}</span>
              <Decision item={c} />
              <ArrowRight size={15} />
            </button>
          ))
        ) : (
          <Empty>Открытых дел по этапу нет.</Empty>
        )}
      </section>
    </div>
  );
}
