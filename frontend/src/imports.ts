import Papa from "papaparse";
import { parsedMinor } from "./model.ts";

export const fields = {
  entity_id: "Идентификатор заказа",
  title: "Название",
  stage: "Этап",
  amount_minor: "Согласованная сумма",
  currency: "Валюта",
  due_at: "Срок оплаты",
  revision: "Редакция",
  earliest_payment_at: "Первое возможное поступление",
} as const;
export type Field = keyof typeof fields;
export type ImportRow = {
  entity_id: string;
  title: string;
  stage: string;
  amount_minor: number;
  currency: string;
  due_at: string;
  revision: number;
  earliest_payment_at?: string;
};
export type SourceTable = { headers: string[]; records: string[][] };
export type Mapping = Partial<Record<Field, number>>;
export const fieldKeys = Object.keys(fields) as Field[];

export function parseCSV(text: string): SourceTable {
  const parsed = Papa.parse<string[]>(text.replace(/^\uFEFF/, ""), {
    skipEmptyLines: "greedy",
    delimitersToGuess: [",", ";", "\t"],
  });
  if (parsed.errors.length) throw Error("Проверьте разделитель, кавычки и структуру CSV.");
  const [raw, ...records] = parsed.data;
  const headers = raw?.map((value) => value.trim()) || [];
  if (
    !headers.length ||
    headers.length > 100 ||
    headers.some((h) => !h) ||
    new Set(headers).size !== headers.length
  )
    throw Error(
      "Каждый столбец CSV должен иметь уникальное название. Допускается до 100 столбцов.",
    );
  if (!records.length || records.length > 200) throw Error("В файле ожидается от 1 до 200 строк.");
  if (records.some((row) => row.length !== headers.length))
    throw Error("Количество полей в каждой строке должно совпадать с заголовком.");
  return { headers, records };
}
export function guessMapping(headers: string[]): Mapping {
  const result: Mapping = {};
  for (const key of fieldKeys) {
    const i = headers.findIndex((h) =>
      [key, fields[key].toLocaleLowerCase("ru")].includes(h.toLocaleLowerCase("ru")),
    );
    if (i >= 0) result[key] = i;
  }
  return result;
}
function zoned(value: unknown) {
  return (
    typeof value === "string" &&
    /(?:Z|[+-]\d{2}:\d{2})$/.test(value) &&
    Number.isFinite(Date.parse(value))
  );
}
function validNumber(value: unknown, max: number): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 1 && value <= max;
}
export function validateImport(input: unknown, live: boolean): ImportRow[] {
  if (!Array.isArray(input) || !input.length || input.length > 200)
    throw Error("В файле ожидается от 1 до 200 строк.");
  const seen = new Set<string>();
  const rows = input.map((row: unknown, i) => {
    if (!row || typeof row !== "object") throw Error("Проверьте строку " + (i + 1) + ".");
    const r = row as Record<string, unknown>;
    const ids = [r.entity_id, r.stage];
    if (
      ids.some((v) => typeof v !== "string" || !/^[A-Za-z0-9_-]{1,60}$/.test(v)) ||
      typeof r.title !== "string" ||
      !r.title.trim() ||
      r.title.length > 120 ||
      r.currency !== "RUB" ||
      !validNumber(r.amount_minor, 1e12) ||
      !validNumber(r.revision, 1e8) ||
      !zoned(r.due_at)
    )
      throw Error(
        "Проверьте идентификаторы, название, валюту, сумму, срок и редакцию в строке " +
          (i + 1) +
          ".",
      );
    if ((live || r.earliest_payment_at != null) && !zoned(r.earliest_payment_at))
      throw Error(
        "Для строки " + (i + 1) + " нужна граница истории earliest_payment_at с часовым поясом.",
      );
    const identity = JSON.stringify(ids);
    if (seen.has(identity)) throw Error("Заказ и этап повторяются в строке " + (i + 1) + ".");
    seen.add(identity);
    return {
      entity_id: r.entity_id as string,
      title: r.title,
      stage: r.stage as string,
      amount_minor: r.amount_minor,
      currency: r.currency,
      due_at: r.due_at as string,
      revision: r.revision,
      ...(r.earliest_payment_at ? { earliest_payment_at: r.earliest_payment_at as string } : {}),
    };
  });
  if (new TextEncoder().encode(JSON.stringify({ rows })).byteLength > 256000)
    throw Error("Импорт после сопоставления превышает размер одного запроса.");
  return rows;
}
export function mappedRows(
  table: SourceTable,
  mapping: Mapping,
  unit: "minor" | "major",
  live: boolean,
): ImportRow[] {
  const used = new Set<number>();
  for (const key of fieldKeys) {
    const index = mapping[key];
    if (index === undefined && key === "earliest_payment_at" && !live) continue;
    if (index === undefined || index < 0 || index >= table.headers.length)
      throw Error("Выберите столбец для поля «" + fields[key] + "».");
    if (used.has(index)) throw Error("Один столбец сопоставлен с несколькими полями.");
    used.add(index);
  }
  const rows = table.records.map((row) => {
    const value = (key: Field) => {
      const index = mapping[key];
      return index === undefined ? "" : row[index].trim();
    };
    const digits = (s: string) => (/^\d+$/.test(s) ? Number(s) : NaN);
    return {
      entity_id: value("entity_id"),
      title: value("title"),
      stage: value("stage"),
      currency: value("currency"),
      due_at: value("due_at"),
      amount_minor:
        unit === "major" ? parsedMinor(value("amount_minor")) : digits(value("amount_minor")),
      revision: digits(value("revision")),
      ...(value("earliest_payment_at")
        ? { earliest_payment_at: value("earliest_payment_at") }
        : {}),
    };
  });
  return validateImport(rows, live);
}
