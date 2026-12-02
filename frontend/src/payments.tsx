import { useState } from "react";
import { Search } from "lucide-react";
import { money, type Obligation, type Workspace } from "./model";
import { Badge, Empty, label } from "./presentation";
export function Payments({ data, select }: { data: Workspace; select: (o: Obligation) => void }) {
  const [query, setQuery] = useState(""),
    [status, setStatus] = useState("");
  const rows = data.payments || [];
  const shown = rows.filter(
    (p) =>
      (!status || p.status === status) &&
      [p.id, p.entity_id, p.stage]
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
            aria-label="Поиск платежей"
            placeholder="Платёж или обязательство"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
        <label className="select-inline">
          <select
            aria-label="Статус платежа"
            value={status}
            onChange={(e) => setStatus(e.target.value)}
          >
            <option value="">Все статусы</option>
            {[...new Set(rows.map((p) => p.status))].map((s) => (
              <option key={s} value={s}>
                {label(s)}
              </option>
            ))}
          </select>
        </label>
      </div>
      {shown.length ? (
        <div className="table-wrap">
          <table className="ledger">
            <thead>
              <tr>
                <th>Платёж</th>
                <th>Состояние</th>
                <th>Этап источника</th>
                <th className="num">Сумма</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((p, i) => {
                const o = data.obligations.find(
                  (o) => o.entity_id === p.entity_id && o.stage === p.stage,
                );
                return (
                  <tr key={p.id + i}>
                    <td>
                      <code>{p.id}</code>
                    </td>
                    <td>
                      <Badge value={p.status}>{label(p.status)}</Badge>
                    </td>
                    <td>
                      {o ? (
                        <button className="row-link" onClick={() => select(o)}>
                          {o.entity_id} · {label(o.stage)}
                        </button>
                      ) : (
                        p.entity_id || "Привязка отсутствует"
                      )}
                    </td>
                    <td className="num">{money(p.amount_minor, p.currency)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <Empty>Платежей по выбранным условиям нет.</Empty>
      )}
    </section>
  );
}
