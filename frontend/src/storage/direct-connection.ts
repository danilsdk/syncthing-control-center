import type { DeviceAgent, TransferTicket } from "../types";

export const browserUnavailable = "Браузер не видит службу. Проверьте сеть устройства, доверие к HTTPS-сертификату и разрешение браузера на доступ к локальной сети.";

export function agentCanTransfer(agent: DeviceAgent, folderId: string) {
  return agent.status === "online" && agent.observation_fresh &&
    !!agent.folders.find((folder) => folder.folder_id === folderId && folder.allow_files) &&
    !!agent.observation?.folders.find((folder) => folder.folder_id === folderId && folder.can_transfer_files);
}

export function endpoint(origin: string) {
  try {
    const url = new URL(origin);
    const permitted = url.protocol === "https:" ||
      (url.protocol === "http:" && ["127.0.0.1", "[::1]"].includes(url.hostname));
    return permitted && url.origin === origin ? origin + "/scc-file/v1" : null;
  } catch {
    return null;
  }
}

export async function probeDevice(origin: string, deviceId: string, signal: AbortSignal) {
  const url = endpoint(origin);
  if (!url) return false;
  try {
    const result = await fetch(url, {
      method: "HEAD", credentials: "omit", redirect: "error", cache: "no-store",
      signal: AbortSignal.any([signal, AbortSignal.timeout(4500)]),
    });
    return result.ok && result.headers.get("X-SCC-Device") === deviceId;
  } catch {
    return false;
  }
}

export async function transfer(
  ticket: TransferTicket,
  expected: { deviceId: string; origin: string; method: "GET" | "PUT"; versionId?: string },
  signal: AbortSignal,
  file?: File,
) {
  const url = endpoint(expected.origin);
  if (!url || ticket.browser_origin !== expected.origin || ticket.device_id !== expected.deviceId ||
      ticket.method !== expected.method || (expected.versionId && ticket.version_id !== expected.versionId))
    throw new Error("Служба в разрешении отличается от выбранной. Обновите данные.");
  if (!await probeDevice(expected.origin, expected.deviceId, signal))
    throw new Error(browserUnavailable);
  const remaining = Date.parse(ticket.expires_at) - Date.now();
  if (!Number.isFinite(remaining) || remaining <= 0)
    throw new Error("Срок разрешения истёк. Получите новое разрешение.");
  const response = await fetch(url, {
    method: expected.method, credentials: "omit", redirect: "error", cache: "no-store",
    headers: { Authorization: "Bearer " + ticket.ticket }, body: file,
    signal: AbortSignal.any([signal, AbortSignal.timeout(Math.min(remaining, 65_000))]),
  }).catch(() => { throw new Error(browserUnavailable); });
  if (response.status !== (expected.method === "PUT" ? 204 : 200) ||
      response.headers.get("X-SCC-Device") !== expected.deviceId)
    throw new Error("Служба не подтвердила передачу. Проверьте режим хранения и доступ к папке.");
  return response;
}
