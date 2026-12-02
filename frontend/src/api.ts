import type { Workspace } from "./model";

async function decode(response: Response): Promise<Workspace> {
  if (!response.ok) {
    const problem = await response.json().catch(() => ({}));
    const message = typeof problem.detail === "string" ? problem.detail : "Запрос не выполнен";
    throw new Error(message + " · HTTP " + response.status);
  }
  return response.json();
}
export const basePath = (profile: string) => "/api/workspace/" + encodeURIComponent(profile);
export async function readWorkspace(profile: string, signal?: AbortSignal) {
  return decode(
    await fetch(basePath(profile), { signal, credentials: "same-origin", cache: "no-store" }),
  );
}
export async function mutate(data: Workspace, path: string, body: object) {
  return decode(
    await fetch(basePath(data.profile) + "/" + path, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": data.csrf_token },
      body: JSON.stringify(body),
    }),
  );
}
