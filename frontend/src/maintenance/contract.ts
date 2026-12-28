import { ProviderError, type Node } from "../types";

export type Copies = Partial<Record<"manual" | "update", string | null>>;
export type Maintenance = {
  version: string;
  build: string;
  postgres: string;
  bundled_syncthing: string | null;
  database_ready: boolean;
  worker_alive: boolean;
  alerts_alive: boolean;
  queued: boolean;
  copies: Copies;
};

function version(value: unknown) {
  return typeof value === "string" && /^v?\d[\w.+-]{0,63}$/.test(value);
}

export function parseMaintenance(value: unknown): Maintenance {
  const data = value as Maintenance;
  if (!data || !version(data.version) || !version(data.postgres) ||
      (data.bundled_syncthing !== null && !version(data.bundled_syncthing)) ||
      typeof data.build !== "string" || !/^[a-f0-9]{64}$/.test(data.build) ||
      [data.database_ready, data.worker_alive, data.alerts_alive, data.queued]
        .some(field => typeof field !== "boolean") ||
      !data.copies || typeof data.copies !== "object" || Array.isArray(data.copies) ||
      Object.entries(data.copies).some(([kind, date]) =>
        !["manual", "update"].includes(kind) || (date !== null &&
          (typeof date !== "string" || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|\+00:00)$/.test(date) ||
            !Number.isFinite(Date.parse(date)))))) {
    throw new ProviderError("Не удалось проверить ответ мастера.", "invalid_response");
  }
  return data;
}

export function deviceStatus(node: Node) {
  if (!node.enabled) return "disabled";
  if (node.is_stale) return "stale";
  if (node.api_status === "ok" && (!node.last_checked_at || node.is_stale !== false)) return "unknown";
  return node.api_status;
}
