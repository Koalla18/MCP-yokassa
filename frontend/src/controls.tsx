import { CreateProfile, ImportPanel } from "./onboarding";
import { useState } from "react";
import { Radio, Search, ShieldCheck } from "lucide-react";
import { ActionRow, type Command } from "./detail";
import { Badge, Empty, Modal, label } from "./presentation";
import {
  modes,
  money,
  obligationBalanceLabel,
  parsedMinor,
  type Case,
  type Workspace,
  type Obligation,
} from "./model";

export function Obligations({
  data,
  select,
  clearOnly = false,
}: {
  data: Workspace;
  clearOnly?: boolean;
  select: (row: Obligation) => void;
}) {
  const [query, setQuery] = useState("");
  const rows = data.obligations
    .filter((o) => !clearOnly || o.disposition === "clear")
    .filter((o) =>
      [o.title, o.entity_id, o.stage, o.id]
        .join(" ")
        .toLocaleLowerCase("ru")
        .includes(query.trim().toLocaleLowerCase("ru")),
    );
  return (
    <section className="panel">
      <div className="tools">
        <div className="search">
          <Search size={16} />
          <input
            aria-label="Поиск обязательств"
            placeholder="Поиск по реестру"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
        <small>{rows.length} этапов</small>
      </div>
      {rows.length ? (
        <div className="table-wrap">
          <table className="ledger">
            <thead>
              <tr>
                <th>Обязательство</th>
                <th>Этап</th>
                <th className="num">Согласовано</th>
                <th className="num">Оплачено</th>
                <th className="num">Остаток / переплата</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((o) => (
                <tr key={o.id}>
                  <td>
                    <button className="row-link" onClick={() => select(o)}>
                      {o.title}
                    </button>
                    <small>
                      {o.entity_id} · ревизия {o.revision}
                    </small>
                  </td>
                  <td>{label(o.stage)}</td>
                  <td className="num">{money(o.due_minor, o.currency)}</td>
                  <td className="num">{money(o.paid_minor, o.currency)}</td>
                  <td className="num">{obligationBalanceLabel(o)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <Empty>Обязательств по запросу нет.</Empty>
      )}
    </section>
  );
}
export function Approvals({
  data,
  run,
  busy,
  select,
}: {
  data: Workspace;
  run: Command;
  busy: boolean;
  select: (c: Case) => void;
}) {
  const candidates = data.cases.filter(
    (c) =>
      c.disposition === "collect" &&
      !data.actions.some(
        (a) =>
          a.case_id === c.id &&
          ["approved", "executing", "uncertain", "pending", "succeeded"].includes(a.status),
      ),
  );
  return (
    <div className="stack">
      <section className="panel">
        <div className="panel-head">
          <h2>Предложения к согласованию</h2>
          <span className="count">{candidates.length}</span>
        </div>
        {candidates.length ? (
          candidates.map((c) => (
            <button key={c.id} className="list-link" onClick={() => select(c)}>
              <span>
                <b>{c.title}</b>
                <small>
                  {c.entity_id} · {label(c.stage)}
                </small>
              </span>
              <b>{money(c.balance_minor, c.currency)}</b>
              <span>Открыть →</span>
            </button>
          ))
        ) : (
          <Empty>Предложений для согласования нет.</Empty>
        )}
      </section>
      <section className="panel">
        <div className="panel-head">
          <h2>Реестр действий</h2>
          <span className="count">{data.actions.length}</span>
        </div>
        {data.actions.length ? (
          data.actions.map((a) => (
            <div key={a.id} className="action-record">
              <span className="action-context">
                {data.cases.find((c) => c.id === a.case_id)?.title || a.case_id}
              </span>
              <ActionRow a={a} data={data} run={run} busy={busy} />
            </div>
          ))
        ) : (
          <Empty>Согласованных действий пока нет.</Empty>
        )}
      </section>
    </div>
  );
}
export function PolicyPanel({ data, run, busy }: { data: Workspace; run: Command; busy: boolean }) {
  const policy = data.policy;
  const [mode, setMode] = useState(policy.mode),
    [limit, setLimit] = useState((policy.limit_minor / 100).toString()),
    [confirm, setConfirm] = useState(false);
  const amount = parsedMinor(limit);
  return (
    <div className="detail-columns">
      <section className="panel">
        <div className="panel-head">
          <h2>Политика исполнения</h2>
          <ShieldCheck size={19} />
        </div>
        <form
          className="panel-pad form"
          onSubmit={(e) => {
            e.preventDefault();
            if (amount !== null) setConfirm(true);
          }}
        >
          <label>
            Режим работы
            <select value={mode} onChange={(e) => setMode(e.target.value)}>
              {Object.entries(modes).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </label>
          <label>
            Лимит одного действия, {policy.currency}
            <input
              value={limit}
              inputMode="decimal"
              onChange={(e) => setLimit(e.target.value)}
              required
            />
          </label>
          <small>Изменение режима или лимита затрагивает будущие финансовые согласования.</small>
          <button
            className="primary"
            disabled={
              busy ||
              amount === null ||
              amount < 1 ||
              (mode === policy.mode && amount === policy.limit_minor)
            }
          >
            Проверить изменения
          </button>
        </form>
      </section>
      <section className="panel">
        <div className="panel-head">
          <h2>Действующие правила</h2>
        </div>
        <dl className="receipt inset">
          {[
            ["Режим", modes[policy.mode] || policy.mode],
            ["Лимит", money(policy.limit_minor, policy.currency)],
            ["Версия", policy.version],
            ["Интервал наблюдения", policy.monitor_interval_seconds + " с"],
          ].map(([k, v]) => (
            <div key={k}>
              <dt>{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
      </section>
      {confirm && amount !== null && (
        <Modal title="Изменение полномочий" onClose={() => setConfirm(false)}>
          <div className="panel-pad">
            <p>
              {modes[policy.mode]} → <strong>{modes[mode]}</strong>
            </p>
            <p>
              {money(policy.limit_minor, policy.currency)} →{" "}
              <strong>{money(amount, policy.currency)}</strong>
            </p>
            <div className="button-group">
              <button
                className="primary"
                disabled={busy}
                onClick={async () => {
                  if (await run("policy", { mode, limit_minor: amount }, "Политика обновлена"))
                    setConfirm(false);
                }}
              >
                Применить политику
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
export function Integrations({
  data,
  run,
  busy,
  openProfile,
}: {
  data: Workspace;
  run: Command;
  busy: boolean;
  openProfile: (id: string) => void;
}) {
  return (
    <div className="stack">
      <section className="panel">
        <div className="panel-head">
          <h2>Источники профиля</h2>
          <Radio size={18} />
        </div>
        {data.integrations.map((i) => (
          <div className="integration" key={i.name}>
            <div>
              <b>{i.name}</b>
              <p>{i.detail}</p>
            </div>
            <Badge value={i.status.toLowerCase()}>{label(i.status)}</Badge>
          </div>
        ))}
      </section>
      {data.mode === "FIXTURE" && <CreateProfile busy={busy} run={run} onCreated={openProfile} />}
      {["FIXTURE", "LIVE MCP"].includes(data.mode) && (
        <ImportPanel data={data} run={run} busy={busy} />
      )}
    </div>
  );
}
