import { useState } from "react";
import { BarChart3, Calculator, ShieldCheck } from "lucide-react";
import {
  assumptions,
  casePatterns,
  emptyScenario,
  scenarioResult,
  type Scenario,
} from "./analytics";
import { money, type Workspace } from "./model";
import { Empty, label } from "./presentation";
const quantity = (v: number, max = 2) =>
  new Intl.NumberFormat("ru-RU", { maximumFractionDigits: max }).format(v);
function scenario(s: Scenario) {
  try {
    return { result: scenarioResult(s), error: "" };
  } catch (e) {
    return {
      result: null,
      error: e instanceof Error ? e.message : "Проверьте введённые значения.",
    };
  }
}
export function Analytics({ data }: { data: Workspace }) {
  const [inputs, setInputs] = useState<Scenario>(emptyScenario);
  const { metrics: m } = data,
    patterns = casePatterns(data.cases);
  const { result, error } = scenario(inputs);
  const costs = Object.entries(m.model_cost_by_currency ?? {
    USD: m.model_cost_microusd ?? (m.model_cost == null ? null : m.model_cost * 1e6),
  });
  return (
    <div className="stack">
      <section className="panel">
        <div className="panel-head">
          <div>
            <h2>Результаты финансовых действий</h2>
            <small>Текущий профиль · источник {data.mode}</small>
          </div>
          <ShieldCheck size={17} />
        </div>
        <div className="kpi-report">
          {[
            [
              "Под вниманием",
              money(m.exposure_minor, m.currency),
              "Подтверждённый непокрытый остаток по открытым делам.",
            ],
            [
              "К восстановлению",
              money(m.recoverable_minor, m.currency),
              "Дела с допустимым шагом по текущей политике.",
            ],
            [
              "Оплачено после действий",
              money(m.recovered_minor, m.currency),
              String(m.recovered_count ?? 0) +
                " независимо подтверждённых оплат до учёта возвратов.",
            ],
          ].map(([title, value, desc]) => (
            <div key={title}>
              <small>{title}</small>
              <strong>{value}</strong>
              <p>{desc}</p>
            </div>
          ))}
        </div>
      </section>
      <div className="detail-columns">
        <section className="panel">
          <div className="panel-head">
            <h2>Типы открытых дел</h2>
            <BarChart3 size={18} />
          </div>
          {patterns.length ? (
            <div className="panel-pad patterns">
              {patterns.map(([kind, n]) => (
                <div key={kind}>
                  <div>
                    <b>{label(kind)}</b>
                    <span>{n}</span>
                  </div>
                  <progress aria-label={label(kind)} value={n} max={data.cases.length} />
                </div>
              ))}
            </div>
          ) : (
            <Empty>Открытых дел для анализа нет.</Empty>
          )}
        </section>
        <section className="panel">
          <div className="panel-head">
            <h2>Контроль исполнения</h2>
          </div>
          <dl className="receipt inset">
            <div>
              <dt>Уникальные блокировки политики</dt>
              <dd>{m.prevented_count ?? "Нет данных"}</dd>
            </div>
            <div>
              <dt>Расследования с вызовом модели</dt>
              <dd>{m.model_runs ?? "Нет данных"}</dd>
            </div>
            <div>
              <dt>Стоимость модели, верхняя оценка</dt>
              <dd>{costs.length ? costs.map(([currency, micro]) =>
                micro == null ? currency + " · нет данных" : quantity(micro / 1e6, 6) + " " + currency
              ).join(" / ") : "Нет данных"}</dd>
            </div>
          </dl>
          <p className="report-note">
            Блокировки учитываются по различным предметам действия. Дополнительная выручка и
            экономия времени требуют сравнения операторов на одинаковых задачах.
          </p>
        </section>
      </div>
      <section className="panel">
        <div className="panel-head">
          <div>
            <h2>Калькулятор ROI</h2>
            <small>Месячный сценарий по вашим предположениям, в рублях</small>
          </div>
          <Calculator size={19} />
        </div>
        <div className="scenario">
          <form className="form scenario-fields" onSubmit={(e) => e.preventDefault()}>
            {(Object.keys(assumptions) as (keyof Scenario)[]).map((k) => (
              <label key={k}>
                {assumptions[k]}
                <input
                  inputMode={k === "volume" ? "numeric" : "decimal"}
                  value={inputs[k]}
                  onChange={(e) => setInputs({ ...inputs, [k]: e.target.value })}
                />
              </label>
            ))}
          </form>
          <div className="scenario-result" aria-live="polite">
            <h3>Прогноз за месяц</h3>
            {error ? (
              <p role="alert">{error}</p>
            ) : result ? (
              <dl className="receipt">
                {[
                  ["Разница во времени", quantity(result.minuteHundredths / 100) + " мин"],
                  ["Стоимость разницы во времени", money(result.laborMinor, "RUB")],
                  ["Расходы на систему", money(result.costMinor, "RUB")],
                  ["Чистый эффект", money(result.netMinor, "RUB")],
                  [
                    "ROI",
                    result.roiBps === null
                      ? "Не определяется при нулевых расходах"
                      : quantity(result.roiBps / 100) + " %",
                  ],
                ].map(([k, v]) => (
                  <div key={k}>
                    <dt>{k}</dt>
                    <dd>{v}</dd>
                  </div>
                ))}
              </dl>
            ) : (
              <p>Заполните семь значений. Для статьи без затрат укажите 0.</p>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}
