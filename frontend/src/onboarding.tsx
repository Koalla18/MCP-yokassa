import { useRef, useState, type FormEvent } from "react";
import { FileUp, Plus } from "lucide-react";
import type { Command } from "./detail";
import {
  fieldKeys,
  fields,
  guessMapping,
  mappedRows,
  parseCSV,
  validateImport,
  type ImportRow,
  type Mapping,
  type SourceTable,
} from "./imports";
import { money, type Workspace } from "./model";
import { label, Modal } from "./presentation";

export function CreateProfile({
  run,
  busy,
  onCreated,
}: {
  run: Command;
  busy: boolean;
  onCreated: (id: string) => void;
}) {
  const [show, setShow] = useState(false),
    [name, setName] = useState(""),
    [id, setId] = useState(""),
    [kind, setKind] = useState("studio");
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (
      await run(
        "profiles",
        { id: id.trim(), name: name.trim(), business_type: kind },
        "Профиль создан",
      )
    ) {
      setShow(false);
      onCreated(id.trim());
    }
  };
  return (
    <section className="panel">
      <div className="panel-head">
        <div>
          <h2>Бизнес-профили</h2>
          <small>Новый профиль получит пустой тестовый реестр</small>
        </div>
        <button className="secondary-btn" onClick={() => setShow(true)} disabled={busy}>
          <Plus size={15} />
          Создать профиль
        </button>
      </div>
      {show && (
        <Modal title="Новый бизнес-профиль" onClose={() => setShow(false)}>
          <form className="panel-pad form" onSubmit={submit}>
            <label>
              Название профиля
              <input
                required
                minLength={2}
                maxLength={60}
                value={name}
                onChange={(e) => setName(e.target.value)}
                autoFocus
              />
            </label>
            <label>
              Идентификатор профиля
              <input
                required
                pattern="[a-z][a-z0-9_\-]{2,31}"
                maxLength={32}
                placeholder="studio-north"
                title="От 3 до 32 символов. Начните со строчной латинской буквы."
                value={id}
                onChange={(e) => setId(e.target.value)}
              />
            </label>
            <label>
              Тип бизнеса
              <select value={kind} onChange={(e) => setKind(e.target.value)}>
                <option value="studio">Студия услуг</option>
                <option value="workshop">Мастерская</option>
              </select>
            </label>
            <div className="button-group">
              <button className="primary" disabled={busy || !name.trim() || !id.trim()}>
                Создать и открыть
              </button>
              <button type="button" className="secondary-btn" onClick={() => setShow(false)}>
                Отмена
              </button>
            </div>
          </form>
        </Modal>
      )}
    </section>
  );
}

export function ImportPanel({ data, run, busy }: { data: Workspace; run: Command; busy: boolean }) {
  const [file, setFile] = useState<{ name: string; rows: ImportRow[] } | null>(null),
    [csv, setCSV] = useState<{ name: string; table: SourceTable } | null>(null),
    [mapping, setMapping] = useState<Mapping>({}),
    [units, setUnits] = useState<"minor" | "major">("minor"),
    [error, setError] = useState(""),
    [confirm, setConfirm] = useState(false);
  const readRevision = useRef(0),
    inputRef = useRef<HTMLInputElement>(null);
  const live = data.mode === "LIVE MCP";
  const read = async (f?: File) => {
    const request = ++readRevision.current;
    setCSV(null);
    setFile(null);
    setError("");
    setConfirm(false);
    setMapping({});
    setUnits("minor");
    if (!f) return;
    try {
      if (f.size > 1_000_000) throw Error("Максимальный размер файла — 1 МБ.");
      const body = await f.text();
      if (request !== readRevision.current) return;
      if (f.name.toLowerCase().endsWith(".csv")) {
        const table = parseCSV(body);
        setCSV({ name: f.name, table });
        setMapping(guessMapping(table.headers));
        return;
      }
      const payload = JSON.parse(body);
      setFile({
        name: f.name,
        rows: validateImport(Array.isArray(payload) ? payload : payload.rows, live),
      });
    } catch (e) {
      if (request === readRevision.current)
        setError(e instanceof Error ? e.message : "Не удалось прочитать файл.");
    }
  };
  const review = (e: FormEvent) => {
    e.preventDefault();
    setError("");
    try {
      if (csv) setFile({ name: csv.name, rows: mappedRows(csv.table, mapping, units, live) });
      else if (!file) return;
      setConfirm(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Проверьте сопоставление.");
    }
  };
  const submit = async () => {
    if (file && (await run("import", { rows: file.rows }, "Обязательства импортированы"))) {
      setConfirm(false);
      setFile(null);
      setCSV(null);
      if (inputRef.current) inputRef.current.value = "";
    }
  };
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Импорт обязательств</h2>
        <FileUp size={19} />
      </div>
      <form onSubmit={review} className="panel-pad form">
        <p>
          Загрузите согласованные этапы синтетических заказов текущего профиля. JSON принимает суммы
          в копейках. Для CSV выберите столбцы и единицы суммы.
        </p>
        {live && (
          <small>
            Каждой строке требуется граница истории earliest_payment_at — самое раннее возможное
            поступление по этапу с часовым поясом.
          </small>
        )}
        <label>
          Файл JSON или CSV
          <input
            ref={inputRef}
            type="file"
            accept=".json,.csv,application/json,text/csv"
            onChange={(e) => void read(e.target.files?.[0])}
          />
        </label>
        {csv && (
          <fieldset className="field-map">
            <legend>Сопоставление столбцов</legend>
            <small>
              {csv.name} · строк {csv.table.records.length}
            </small>
            <div>
              {fieldKeys.map((key) => (
                <label key={key}>
                  {fields[key]}
                  {key === "earliest_payment_at" && !live ? " · необязательно" : ""}
                  <select
                    aria-label={fields[key]}
                    value={mapping[key] ?? ""}
                    required={key !== "earliest_payment_at" || live}
                    onChange={(e) => {
                      const selected = e.target.value;
                      setMapping((prev) => ({
                        ...prev,
                        [key]: selected === "" ? undefined : Number(selected),
                      }));
                      setFile(null);
                    }}
                  >
                    <option value="">Выберите столбец</option>
                    {csv.table.headers.map((h, i) => (
                      <option key={h} value={i}>
                        {h}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
              <label>
                Единицы суммы
                <select
                  value={units}
                  onChange={(e) => {
                    setUnits(e.target.value as "minor" | "major");
                    setFile(null);
                  }}
                >
                  <option value="minor">Копейки</option>
                  <option value="major">Рубли</option>
                </select>
              </label>
            </div>
          </fieldset>
        )}
        <details>
          <summary>Формат бизнес-данных</summary>
          <pre>
            {JSON.stringify(
              [
                {
                  entity_id: "EX-203",
                  title: "Заказ EX-203",
                  stage: "full",
                  amount_minor: 690000,
                  currency: "RUB",
                  due_at: "2026-12-01T10:00:00Z",
                  revision: 1,
                  ...(live ? { earliest_payment_at: "2026-11-01T00:00:00Z" } : {}),
                },
              ],
              null,
              2,
            )}
          </pre>
          <small>
            В CSV первая строка содержит названия столбцов. Разделители — запятая, точка с запятой
            или табуляция.
          </small>
        </details>
        {error && <p role="alert">{error}</p>}
        <button className="secondary-btn" disabled={busy || (!csv && !file)}>
          <FileUp size={14} />
          Проверить импорт
        </button>
      </form>
      {confirm && file && (
        <Modal title="Подтвердить импорт" onClose={() => setConfirm(false)}>
          <div className="panel-pad">
            <p>
              {file.name} · строк {file.rows.length}. Источник обязательств FIXTURE, профиль{" "}
              {data.profiles.find((p) => p.id === data.profile)?.name}.
            </p>
            <p>Вы подтверждаете суммы и редакции этапов как согласованные бизнесом.</p>
            <ul className="preview">
              {file.rows.map((r, i) => (
                <li key={i}>
                  {r.entity_id} · {label(r.stage)} · {money(r.amount_minor, r.currency)} · версия{" "}
                  {r.revision}
                </li>
              ))}
            </ul>
            <div className="button-group">
              <button className="primary" disabled={busy} onClick={submit}>
                Импортировать {file.rows.length} строк
              </button>
              <button className="secondary-btn" onClick={() => setConfirm(false)}>
                Отмена
              </button>
            </div>
          </div>
        </Modal>
      )}
    </section>
  );
}
