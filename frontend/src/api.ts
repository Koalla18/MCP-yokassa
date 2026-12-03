import type { PolicyPreview, Workspace } from "./model";

async function decode<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const problem = await response.json().catch(() => ({}));
    const message = typeof problem.detail === "string" ? problem.detail : "Запрос не выполнен";
    throw new Error(message + " · HTTP " + response.status);
  }
  return response.json();
}
export const basePath = (profile: string) => "/api/workspace/" + encodeURIComponent(profile);
export async function readWorkspace(profile: string, signal?: AbortSignal) {
  return decode<Workspace>(
    await fetch(basePath(profile), { signal, credentials: "same-origin", cache: "no-store" }),
  );
}
async function post<T>(data: Workspace, path: string, body: object) {
  return decode<T>(
    await fetch(basePath(data.profile) + "/" + path, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": data.csrf_token },
      body: JSON.stringify(body),
    }),
  );
}

export function mutate(data: Workspace, path: string, body: object) {
  return post<Workspace>(data, path, body);
}
export function previewPolicy(data: Workspace, mode: string, limit_minor: number) {
  return post<PolicyPreview>(data, "policy/preview", { mode, limit_minor });
}
