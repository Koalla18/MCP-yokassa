import { useState, type FormEvent } from "react";
import { FileUp, Radio, Search, ShieldCheck } from "lucide-react";
import { ActionRow, type Command } from "./detail";
import { Badge, Empty, Modal, label } from "./presentation";
import { modes, money, parsedMinor, type Case, type Workspace, type Obligation } from "./model";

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
                <th className="num">Остаток</th>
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
                  <td className="num">{money(o.due_minor - o.paid_minor, o.currency)}</td>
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
type ImportRow = {
  entity_id: string;
  title: string;
  stage: string;
  amount_minor: number;
  currency: string;
  due_at: string;
  revision: number;
  earliest_payment_at?: string;
};
export function Integrations({
  data,
  run,
  busy,
}: {
  data: Workspace;
  run: Command;
  busy: boolean;
}) {
  const [file, setFile] = useState<{ name: string; rows: ImportRow[] } | null>(null),
    [error, setError] = useState(""),
    [confirm, setConfirm] = useState(false);
  const read = async (f?: File) => {
    setFile(null);
    setError("");
    if (!f) return;
    try {
      if (f.size > 1_000_000) throw Error("Максимальный размер файла — 1 МБ.");
      const payload = JSON.parse(await f.text()),
        rows = Array.isArray(payload) ? payload : payload.rows;
      if (!Array.isArray(rows) || !rows.length || rows.length > 200)
        throw Error("В файле ожидается от 1 до 200 строк.");
      for (const [index, r] of rows.entries()) {
        if (
          data.mode === "LIVE MCP" &&
          (!r ||
            typeof r.earliest_payment_at !== "string" ||
            !/(?:Z|[+-]\d{2}:\d{2})$/.test(r.earliest_payment_at) ||
            Number.isNaN(Date.parse(r.earliest_payment_at)))
        )
          throw Error(
            "Для строки " +
              (index + 1) +
              " нужна граница истории earliest_payment_at с часовым поясом.",
          );
        if (
          !r ||
          ["entity_id", "title", "stage", "currency", "due_at"].some(
            (k) => typeof r[k] !== "string" || !r[k].trim(),
          ) ||
          r.currency !== "RUB" ||
          !Number.isSafeInteger(r.amount_minor) ||
          r.amount_minor <= 0 ||
          !Number.isSafeInteger(r.revision) ||
          r.revision < 1
        )
          throw Error("Проверьте поля строки " + (index + 1) + ".");
      }
      setFile({
        name: f.name,
        rows: rows.map(
          ({
            entity_id,
            title,
            stage,
            amount_minor,
            currency,
            due_at,
            revision,
            earliest_payment_at,
          }: ImportRow) => ({
            entity_id,
            title,
            stage,
            amount_minor,
            currency,
            due_at,
            revision,
            ...(earliest_payment_at ? { earliest_payment_at } : {}),
          }),
        ),
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось открыть файл");
    }
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (file) setConfirm(true);
  };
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
      {["FIXTURE", "LIVE MCP"].includes(data.mode) && (
        <section className="panel">
          <div className="panel-head">
            <h2>Импорт обязательств</h2>
            <FileUp size={19} />
          </div>
          <form onSubmit={submit} className="panel-pad form">
            <p>
              Загрузите согласованные этапы синтетических заказов текущего профиля. Суммы
              указываются в копейках.{" "}
              {data.mode === "LIVE MCP" &&
                "Для каждой строки укажите earliest_payment_at — самое раннее возможное поступление по этапу с часовым поясом."}
            </p>
            <label>
              Файл JSON
              <input
                type="file"
                accept=".json,application/json"
                onChange={(e) => void read(e.target.files?.[0])}
              />
            </label>
            <details>
              <summary>Формат строки</summary>
              <pre>
                {JSON.stringify(
                  {
                    entity_id: "EX-203",
                    title: "Заказ EX-203",
                    stage: "full",
                    amount_minor: 690000,
                    currency: "RUB",
                    due_at: "2026-12-01T10:00:00Z",
                    revision: 1,
                    ...(data.mode === "LIVE MCP"
                      ? { earliest_payment_at: "2026-11-01T00:00:00Z" }
                      : {}),
                  },
                  null,
                  2,
                )}
              </pre>
              <small>Оберните строки в массив JSON.</small>
            </details>
            {error && <p role="alert">{error}</p>}
            <button className="secondary-btn" disabled={busy || !file}>
              <FileUp size={14} />
              Проверить импорт
            </button>
          </form>
        </section>
      )}
      {confirm && file && (
        <Modal title="Подтвердить импорт" onClose={() => setConfirm(false)}>
          <div className="panel-pad">
            <p>
              {file.name} · строк {file.rows.length}. Источник обязательств FIXTURE, профиль{" "}
              {data.profiles.find((p) => p.id === data.profile)?.name}.
            </p>
            <p>
              Подтверждая импорт, вы принимаете указанные суммы и редакции как согласованные
              бизнесом.
            </p>
            <ul className="preview">
              {file.rows.slice(0, 10).map((r, i) => (
                <li key={i}>
                  {r.entity_id} · {label(r.stage)} · {money(r.amount_minor, r.currency)}
                </li>
              ))}
            </ul>
            <div className="button-group">
              <button
                className="primary"
                disabled={busy}
                onClick={async () => {
                  if (await run("import", { rows: file.rows }, "Обязательства импортированы")) {
                    setConfirm(false);
                    setFile(null);
                  }
                }}
              >
                Импортировать {file.rows.length} строк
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
