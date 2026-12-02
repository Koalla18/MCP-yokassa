import { useState } from "react";
import { ArrowDownUp, ArrowRight, Search, SlidersHorizontal } from "lucide-react";
import { filterCases, dispositions, money, type Filter, type Case } from "./model";
import { Decision, Empty, Priority, label } from "./presentation";

export function CaseTable({
  items,
  select,
  compact = false,
}: {
  items: Case[];
  select: (c: Case) => void;
  compact?: boolean;
}) {
  if (!items.length) return <Empty>Дела по выбранным условиям отсутствуют.</Empty>;
  return (
    <div className="table-wrap">
      <table className={"ledger cases " + (compact ? "condensed" : "")}>
        <thead>
          <tr>
            <th>Дело / обязательство</th>
            <th>Решение</th>
            {!compact && <th>Приоритет</th>}
            <th className="num">Сумма дела</th>
            <th aria-label="Открыть"></th>
          </tr>
        </thead>
        <tbody>
          {items.map((c) => (
            <tr key={c.id}>
              <td>
                <button className="row-link" onClick={() => select(c)}>
                  {c.title}
                </button>
                <small>
                  {c.entity_id} <span> / </span> {label(c.kind)}
                </small>
              </td>
              <td>
                <Decision item={c} />
              </td>
              {!compact && (
                <td>
                  <Priority item={c} />
                </td>
              )}
              <td className="num">
                {money(c.overpaid_minor || c.observed_minor || c.balance_minor, c.currency)}
                <small>
                  {c.overpaid_minor ? "Переплата" : c.observed_minor ? "Поступление" : "Остаток"}
                </small>
              </td>
              <td>
                <button
                  className="open"
                  onClick={() => select(c)}
                  aria-label={"Открыть дело " + c.entity_id}
                >
                  <ArrowRight size={15} />
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
export function Queue({
  items,
  initial,
  select,
}: {
  items: Case[];
  initial: Filter;
  select: (c: Case) => void;
}) {
  const [query, setQuery] = useState(""),
    [filter, setFilter] = useState<Filter>(initial),
    [priority, setPriority] = useState(""),
    [kind, setKind] = useState(""),
    [sort, setSort] = useState("priority");
  const filtered = filterCases(items, query, filter, priority, sort, kind);
  return (
    <section className="panel">
      <div className="tools">
        <div className="search">
          <Search size={16} />
          <input
            aria-label="Поиск дел"
            placeholder="Найти дело или обязательство"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
        <label className="select-inline">
          <SlidersHorizontal size={14} />
          <select
            aria-label="Фильтр решений"
            value={filter}
            onChange={(e) => setFilter(e.target.value as Filter)}
          >
            <option value="all">Все решения</option>
            {Object.entries(dispositions).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
        </label>
        <label className="select-inline">
          <ArrowDownUp size={14} />
          <select aria-label="Сортировка" value={sort} onChange={(e) => setSort(e.target.value)}>
            <option value="priority">По приоритету</option>
            <option value="amount">По сумме в валюте</option>
          </select>
        </label>
      </div>
      <div className="tools secondary">
        <select
          aria-label="Фильтр приоритета"
          value={priority}
          onChange={(e) => setPriority(e.target.value)}
        >
          <option value="">Все приоритеты</option>
          <option value="high">Высокий</option>
          <option value="medium">Средний</option>
          <option value="low">Низкий</option>
        </select>
        <select aria-label="Фильтр типа" value={kind} onChange={(e) => setKind(e.target.value)}>
          <option value="">Все типы</option>
          {[...new Set(items.map((c) => c.kind))].sort().map((k) => (
            <option key={k} value={k}>
              {label(k)}
            </option>
          ))}
        </select>
        <small>Дел в выборке · {filtered.length}</small>
      </div>
      <CaseTable items={filtered} select={select} />
    </section>
  );
}
