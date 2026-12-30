import type { DeviceAgent } from "../../types";

type Target = {
  copy: string; directory: string; local_device: string; peer_device: string; ignore_rules: boolean;
};
export type Addition = Target & { id: string; filename: string; size: number; sha256: string };
export type Selection = Addition & { state: "selected"; expires_in: number };
export type Receipt = Addition & { state: "published"; observation: "pending"; verified: false };
export type Progress = {
  local: "current" | "changed" | "unknown";
  observation: "pending" | "unavailable" | "observed";
  independent: boolean; version?: string;
};
export type Available = Target & { state: "available"; last: Receipt | null; progress?: Progress | null };
export type Group = { copy: string; source: DeviceAgent; peer: DeviceAgent };

function name(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= 255 &&
    !/[\\/\p{Cc}\p{Cf}]/u.test(value) && value !== "." && value !== "..";
}

function target(value: unknown, group: Group): value is Target {
  const data = value as Partial<Target> | null;
  return data?.copy === group.copy && data.local_device === group.source.device_id &&
    data.peer_device === group.peer.device_id && group.source.device_id !== group.peer.device_id &&
    name(data.directory) && typeof data.ignore_rules === "boolean";
}

function addition(value: unknown, group: Group): value is Addition {
  const row = value as Addition;
  return target(value, group) && typeof row.id === "string" && /^[0-9a-f]{32}$/.test(row.id) &&
    name(row.filename) && Number.isInteger(row.size) && row.size > 0 && row.size <= 15 * 1024 * 1024 &&
    typeof row.sha256 === "string" && /^[0-9a-f]{64}$/.test(row.sha256);
}

export function selected(value: unknown, group: Group): value is Selection {
  const row = value as Selection;
  return addition(value, group) && row.state === "selected" && Number.isInteger(row.expires_in) &&
    row.expires_in > 0 && row.expires_in <= 120;
}

export function published(value: unknown, group: Group, expected?: Selection): value is Receipt {
  const row = value as Receipt;
  return addition(value, group) && row.state === "published" &&
    row.observation === "pending" && row.verified === false && (!expected ||
      (row.id === expected.id && row.filename === expected.filename && row.sha256 === expected.sha256 &&
        row.size === expected.size && row.directory === expected.directory &&
        row.ignore_rules === expected.ignore_rules));
}

function validProgress(value: Progress | null | undefined) {
  if (value == null) return true;
  if (value.observation === "observed") {
    return value.local === "current" && typeof value.independent === "boolean" &&
      typeof value.version === "string" && name(value.version);
  }
  if (value.independent !== false || value.version !== undefined) return false;
  return (value.local === "current" && value.observation === "pending") ||
    (value.observation === "unavailable" &&
      (value.local === "unknown" || value.local === "changed" || value.local === "current"));
}

export function available(value: unknown, group: Group): value is Available {
  const row = value as Available;
  return target(value, group) && row.state === "available" &&
    (row.last === null ? row.progress == null : (published(row.last, group) &&
      row.last.directory === row.directory && row.last.ignore_rules === row.ignore_rules &&
      validProgress(row.progress)));
}
