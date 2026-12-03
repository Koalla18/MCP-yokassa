import { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  ArrowLeft,
  Blocks,
  BookMarked,
  BarChart3,
  ChevronDown,
  ChevronRight,
  ClipboardCheck,
  FlaskConical,
  FolderKanban,
  Gauge,
  Landmark,
  Layers3,
  ListChecks,
  Menu,
  Play,
  RadioTower,
  Settings2,
  ShieldCheck,
  X,
} from "lucide-react";
import { readWorkspace, mutate } from "./api";
import { Approvals, Integrations, Obligations, PolicyPanel } from "./controls";
import { CaseDetail, ObligationDetail, type Command } from "./detail";
import { environmentLabel, type Case, type Filter, type Workspace } from "./model";
import { Analytics } from "./analytics-view";
import { Overview } from "./overview";
import { Payments } from "./payments";
import { ActivityList } from "./presentation";
import { Queue } from "./queue";

const sections = [
  { key: "overview", name: "Обзор", icon: Gauge, desc: "Состояние обязательств и решений агента" },
  {
    key: "cases",
    name: "Инциденты",
    icon: FolderKanban,
    desc: "Очередь решений и финансовых отклонений",
  },
  {
    key: "obligations",
    name: "Обязательства",
    icon: BookMarked,
    desc: "Согласованные этапы, оплаты и остатки",
  },
  {
    key: "payments",
    name: "Платежи",
    icon: Landmark,
    desc: "Наблюдения источника и связи с этапами обязательств",
  },
  {
    key: "actions",
    name: "Согласования",
    icon: ClipboardCheck,
    desc: "Предложения агента, разрешения оператора и проверка исполнения",
  },
  {
    key: "activity",
    name: "Журнал агента",
    icon: Activity,
    desc: "Хронология действий в выбранном профиле",
  },
  {
    key: "analytics",
    name: "Аналитика",
    icon: BarChart3,
    desc: "Фактические результаты сверки и сценарии экономики",
  },
  {
    key: "policy",
    name: "Политики",
    icon: ShieldCheck,
    desc: "Режим автономности и лимиты финансовых действий",
  },
  {
    key: "integrations",
    name: "Интеграции",
    icon: Blocks,
    desc: "Платёжный контур, модель и бизнес-данные",
  },
] as const;
type View = (typeof sections)[number]["key"];
type Route = { view: View; id?: string; filter?: Filter };
function fromHash(): Route {
  const q = new URLSearchParams(window.location.hash.slice(1));
  const view = sections.find((s) => s.key === q.get("view"))?.key || "overview";
  const filter = q.get("filter") as Filter | null;
  return {
    view,
    id: q.get("id") || undefined,
    filter:
      filter && ["all", "collect", "observe", "clear", "review"].includes(filter)
        ? filter
        : undefined,
  };
}
function navigate(view: View, id?: string, filter?: Filter) {
  const query = new URLSearchParams({ view });
  if (id) query.set("id", id);
  if (filter) query.set("filter", filter);
  window.location.hash = query.toString();
}
export function App() {
  const [profile, setProfile] = useState(""),
    [data, setData] = useState<Workspace | null>(null),
    [route, setRoute] = useState<Route>(fromHash),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [notice, setNotice] = useState(""),
    [retry, setRetry] = useState(0),
    [nav, setNav] = useState(false);
  const lock = useRef(false);
  useEffect(() => {
    const h = () => {
      setRoute(fromHash());
      setNav(false);
      setNotice("");
      window.scrollTo({ top: 0 });
    };
    window.addEventListener("hashchange", h);
    return () => window.removeEventListener("hashchange", h);
  }, []);
  useEffect(() => {
    if (profile) return;
    const controller = new AbortController();
    void (async () => {
      try {
        const config = await fetch("/api/config", {
          signal: controller.signal,
          credentials: "same-origin",
        });
        if (!config.ok && config.status !== 404)
          throw Error("Конфигурация недоступна · HTTP " + config.status);
        const value = config.ok ? await config.json() : null;
        if (!controller.signal.aborted) setProfile(value?.default_profile || "studio");
      } catch (e) {
        if (!controller.signal.aborted)
          setError(e instanceof Error ? e.message : "Ошибка конфигурации");
      }
    })();
    return () => controller.abort();
  }, [profile, retry]);
  useEffect(() => {
    if (!profile) return;
    const controller = new AbortController();
    setData(null);
    setError("");
    setNotice("");
    readWorkspace(profile, controller.signal)
      .then((w) => {
        if (!controller.signal.aborted) setData(w);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message);
      });
    return () => controller.abort();
  }, [profile, retry]);
  const run: Command = useCallback(
    async (path, body = {}, message = "Изменения сохранены") => {
      if (!data || lock.current) return false;
      lock.current = true;
      setBusy(true);
      setError("");
      setNotice("");
      try {
        setData(await mutate(data, path, body));
        setNotice(message);
        return true;
      } catch (e) {
        setError(e instanceof Error ? e.message : "Ошибка соединения");
        return false;
      } finally {
        setBusy(false);
        lock.current = false;
      }
    },
    [data],
  );
  const section = sections.find((s) => s.key === route.view)!;
  const selected =
    route.view === "cases" && route.id ? data?.cases.find((c) => c.id === route.id) : undefined;
  const obligation =
    route.view === "obligations" && route.id
      ? data?.obligations.find((o) => o.id === route.id)
      : undefined;
  const detail = Boolean(route.id && (route.view === "cases" || route.view === "obligations"));
  const heading =
    selected?.title ||
    obligation?.title ||
    (detail ? "Запись завершена" : section.name === "Обзор" ? "Финансовый обзор" : section.name);
  const selectCase = (c: Case) => navigate("cases", c.id);
  const profileName = data?.profiles.find((p) => p.id === data.profile)?.name;
  const switchProfile = (value: string, view: View = "overview") => {
    if (lock.current) return;
    setData(null);
    setProfile(value);
    navigate(view);
    setNav(false);
  };
  return (
    <div className="shell">
      {nav && (
        <button className="backdrop" aria-label="Закрыть навигацию" onClick={() => setNav(false)} />
      )}
      <aside className={"sidebar" + (nav ? " shown" : "")}>
        <a className="wordmark" href="#view=overview">
          <img src="/mark.svg" alt="" width="35" height="35" />
          <span>
            PaymentOps<small>AUTOPILOT</small>
          </span>
        </a>
        <div className="profile-switch">
          <i>
            <Landmark size={17} />
          </i>
          <label>
            <small>Бизнес-профиль</small>
            <select
              aria-label="Бизнес-профиль"
              disabled={!data || busy}
              value={profile}
              onChange={(e) => switchProfile(e.target.value)}
            >
              {(data?.profiles || [{ id: profile, name: "Загрузка…" }]).map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          <ChevronDown size={14} />
        </div>
        <nav aria-label="Основная навигация">
          {sections.map((s, i) => (
            <div key={s.key}>
              {(i === 0 || s.key === "policy") && (
                <p className="nav-group">{i === 0 ? "РАБОЧЕЕ МЕСТО" : "УПРАВЛЕНИЕ"}</p>
              )}
              <button
                aria-current={route.view === s.key ? "page" : undefined}
                className={"nav-item" + (route.view === s.key ? " active" : "")}
                onClick={() => {
                  navigate(s.key);
                  setNav(false);
                }}
              >
                <s.icon size={18} />
                <span>{s.name}</span>
                {s.key === "cases" &&
                  !!data?.cases.filter((c) => c.disposition !== "clear").length && (
                    <em>{data.cases.filter((c) => c.disposition !== "clear").length}</em>
                  )}
              </button>
            </div>
          ))}
        </nav>
        <div className="sidebar-source">
          <span className="online-dot" />
          <div>
            <small>Источник рабочего места</small>
            <strong>{data?.mode || "Подключение…"}</strong>
          </div>
        </div>
      </aside>
      <div className="main">
        <header className="topbar">
          <div className="crumb">
            <button className="icon-btn mobile" aria-label="Меню" onClick={() => setNav(!nav)}>
              <Menu size={19} />
            </button>
            <Layers3 size={15} />
            <span>Рабочее место</span>
            <ChevronRight size={14} />
            <b>{section.name}</b>
          </div>
          {data && (
            <span className={"environment " + (data.mode === "FIXTURE" ? "fixture" : "")}>
              <FlaskConical size={14} />
              {environmentLabel(data.mode)}
            </span>
          )}
        </header>
        <main>
          <div className="page-title">
            <div>
              {detail && (
                <button className="back" onClick={() => navigate(section.key)}>
                  <ArrowLeft size={15} />
                  {section.name}
                </button>
              )}
              <h1>{heading}</h1>
              <p>{detail ? profileName : section.desc}</p>
            </div>
            {data && (
              <button
                disabled={busy}
                className="primary scan"
                onClick={() => run("scan", {}, "Сверка завершена")}
              >
                <Play size={15} fill="currentColor" />
                {busy ? "Обработка…" : "Запустить сверку"}
              </button>
            )}
          </div>
          {error && (
            <div role="alert" className="alert error">
              {error}
              <button
                onClick={() => {
                  if (data) {
                    setError("");
                  } else {
                    setRetry((v) => v + 1);
                  }
                }}
              >
                {data ? "Закрыть" : "Повторить"}
              </button>
            </div>
          )}
          {notice && (
            <div role="status" className="alert success">
              {notice}
              <button aria-label="Скрыть уведомление" onClick={() => setNotice("")}>
                <X size={15} />
              </button>
            </div>
          )}
          {!data && !error && (
            <div role="status" className="loading">
              <RadioTower size={22} /> Получаем данные рабочего места…
            </div>
          )}
          {data && (
            <div key={data.profile}>
              {route.view === "overview" && (
                <Overview
                  data={data}
                  select={selectCase}
                  queue={(f) => navigate("cases", undefined, f)}
                  open={navigate}
                  openObligation={(o) => navigate("obligations", o.id)}
                />
              )}
              {route.view === "cases" && !detail && (
                <Queue
                  key={route.filter}
                  items={data.cases}
                  initial={route.filter || "all"}
                  select={selectCase}
                />
              )}
              {selected && (
                <CaseDetail key={selected.id} data={data} record={selected} busy={busy} run={run} />
              )}
              {route.view === "obligations" && !detail && (
                <Obligations
                  data={data}
                  clearOnly={route.filter === "clear"}
                  select={(o) => navigate("obligations", o.id)}
                />
              )}
              {obligation && (
                <ObligationDetail
                  record={obligation}
                  data={data}
                  select={selectCase}
                  selectStage={(o) => navigate("obligations", o.id)}
                />
              )}
              {detail && !selected && !obligation && (
                <section className="panel panel-pad">
                  <p>
                    Запись отсутствует в текущей сверке. Исполнение и подтверждённый результат
                    сохраняются в реестре действий.
                  </p>
                  <button className="secondary-btn" onClick={() => navigate("actions")}>
                    <ListChecks size={15} />
                    Открыть согласования
                  </button>
                </section>
              )}
              {route.view === "activity" && (
                <section className="panel">
                  <div className="panel-head">
                    <h2>События профиля</h2>
                    <span className="count">{data.activity.length}</span>
                  </div>
                  <ActivityList
                    rows={[...data.activity].sort((a, b) => b.at.localeCompare(a.at))}
                  />
                </section>
              )}
              {route.view === "analytics" && <Analytics data={data} />}
              {route.view === "payments" && (
                <Payments data={data} select={(o) => navigate("obligations", o.id)} />
              )}
              {route.view === "actions" && (
                <Approvals data={data} select={selectCase} run={run} busy={busy} />
              )}
              {route.view === "policy" && (
                <PolicyPanel data={data} run={run} busy={busy} key={data.policy.version} />
              )}
              {route.view === "integrations" && (
                <Integrations
                  openProfile={(id) => switchProfile(id, "integrations")}
                  data={data}
                  run={run}
                  busy={busy}
                />
              )}
            </div>
          )}
        </main>
        <footer>
          <span>PaymentOps Autopilot</span>
          <span>
            <Settings2 size={13} />
            {profileName || "Рабочее место"}
          </span>
        </footer>
      </div>
    </div>
  );
}
