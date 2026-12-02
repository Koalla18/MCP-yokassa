import {
  Activity as Pulse,
  ArrowRight,
  ArrowUpRight,
  CircleCheck,
  CircleDollarSign,
  ClipboardCheck,
  Eye,
  Flag,
  Layers3,
  ShieldCheck,
} from "lucide-react";
import {
  filterCases,
  money,
  timestamp,
  type Case,
  type Obligation,
  type Workspace,
  type Filter,
} from "./model";
import { ActivityList } from "./presentation";
import { CaseTable } from "./queue";
export function Overview({
  data,
  select,
  queue,
  open,
  openObligation,
}: {
  data: Workspace;
  select: (c: Case) => void;
  queue: (f: Filter) => void;
  open: (
    v: "actions" | "activity" | "integrations" | "obligations",
    id?: string,
    filter?: Filter,
  ) => void;
  openObligation: (o: Obligation) => void;
}) {
  const { metrics: m, cases, actions } = data,
    unit = m.currency;
  const orderedActivity = [...data.activity].sort((a, b) => b.at.localeCompare(a.at));
  const lastScan = orderedActivity.find((a) => a.kind.toLowerCase().includes("scan"));
  const resolved = data.obligations.filter((o) => o.disposition === "clear");
  const twin = cases.find(
    (c) =>
      c.kind === "overpayment" &&
      c.graph?.edges.filter((e) => e.relation === "allocated_payment").length === 2,
  );
  const staged = resolved.find(
    (o) =>
      o.kind === "paid" &&
      data.obligations.filter((s) => s.entity_id === o.entity_id).length === 2 &&
      data.obligations
        .filter((s) => s.entity_id === o.entity_id)
        .every(
          (s) =>
            s.kind === "paid" &&
            s.graph?.edges.filter((e) => e.relation === "allocated_payment").length === 1,
        ),
  );
  const cells = [
    { title: "К согласованию", type: "collect", icon: ClipboardCheck },
    { title: "Ручная проверка", type: "review", icon: Flag },
    { title: "Наблюдение", type: "observe", icon: Eye },
    { title: "Сверено", type: "clear", icon: CircleCheck },
  ] as const;
  const work = filterCases(
    cases.filter((c) => c.disposition !== "clear"),
    "",
    "all",
    "",
    "priority",
  );
  return (
    <div className="stack">
      <section className="summary-grid" aria-label="Финансовые показатели">
        <button className="feature-metric" onClick={() => queue("all")}>
          <span>
            <Layers3 size={16} /> Обязательства под вниманием
          </span>
          <strong>{money(m.exposure_minor, unit)}</strong>
          <small>
            Положительный остаток по делам <ArrowUpRight size={15} />
          </small>
        </button>
        <button className="metric" onClick={() => queue("collect")}>
          <span>
            <CircleDollarSign size={16} /> К восстановлению
          </span>
          <strong>{money(m.recoverable_minor, unit)}</strong>
          <small>
            {data.policy.mode === "assisted"
              ? "По действующей политике"
              : "Текущий режим ограничивает исполнение"}{" "}
            <ArrowUpRight size={14} />
          </small>
        </button>
        <button className="metric" onClick={() => open("actions")}>
          <span>
            <ShieldCheck size={16} /> Оплачено после действий
          </span>
          <strong>{money(m.recovered_minor, unit)}</strong>
          <small>
            Подтверждено до учёта возвратов <ArrowUpRight size={14} />
          </small>
        </button>
      </section>
      <section className="panel decision-strip">
        <div className="strip-title">
          <Pulse size={17} />
          <b>Результаты сверки</b>
          <small>{cases.length + resolved.length} решений</small>
        </div>
        <div className="strip-items">
          {cells.map(({ title, type, icon: Icon }) => (
            <button
              onClick={() =>
                type === "clear" ? open("obligations", undefined, "clear") : queue(type)
              }
              key={type}
            >
              <i className={"square " + type}>
                <Icon size={16} />
              </i>
              <span>{title}</span>
              <b>
                {type === "clear"
                  ? resolved.length
                  : cases.filter((c) => c.disposition === type).length}
              </b>
            </button>
          ))}
        </div>
      </section>
      {twin && staged && (
        <section className="panel contrast">
          <div className="panel-head">
            <h2>Два поступления по заказу</h2>
            <Layers3 size={16} />
          </div>
          <div>
            <button onClick={() => select(twin)}>
              <small>{twin.entity_id} · один этап</small>
              <b>Возможная переплата</b>
              <span>
                {money(twin.paid_minor, twin.currency)} оплачено · граф дела{" "}
                <ArrowRight size={14} />
              </span>
            </button>
            <button onClick={() => openObligation(staged)}>
              <small>{staged.entity_id} · два этапа</small>
              <b>Аванс и остаток сверены</b>
              <span>
                Оплата каждого этапа подтверждена <ArrowRight size={14} />
              </span>
            </button>
          </div>
        </section>
      )}
      <div className="overview-body">
        <section className="panel">
          <div className="panel-head">
            <div>
              <h2>Очередь дел</h2>
              <small>Открытые дела по приоритету</small>
            </div>
            <button className="text-btn" onClick={() => queue("all")}>
              Все дела <ArrowRight size={14} />
            </button>
          </div>
          <CaseTable compact items={work.slice(0, 6)} select={select} />
        </section>
        <section className="panel">
          <div className="panel-head">
            <h2>Журнал агента</h2>
            <button
              className="icon-btn"
              onClick={() => open("activity")}
              aria-label="Открыть журнал"
            >
              <ArrowUpRight size={17} />
            </button>
          </div>
          <ActivityList compact rows={orderedActivity.slice(0, 4)} />
        </section>
      </div>
      <section className="panel operational">
        <div>
          <small>Последняя сверка</small>
          <b>{timestamp(data.scanned_at || lastScan?.at)}</b>
        </div>
        <button onClick={() => open("obligations")}>
          <small>Этапов в реестре</small>
          <b>{data.obligations.length}</b>
        </button>
        <button onClick={() => open("actions")}>
          <small>Согласовано к исполнению</small>
          <b>{actions.filter((a) => a.status === "approved").length}</b>
        </button>
        <button onClick={() => open("integrations")}>
          <small>Источники и подключения</small>
          <b>
            {data.integrations.length} <ArrowUpRight size={15} />
          </b>
        </button>
      </section>
    </div>
  );
}
