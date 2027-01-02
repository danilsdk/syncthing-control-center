import { ProviderError, type DeviceAgent, type Folder } from "../types";
import type { ApiProvider } from "../provider";

export const steps = {
  add_device: "Связать устройства",
  create_folder: "Подключить папку",
  add_member: "Добавить участника",
};
export const attempts = {
  started: "Проверяем",
  verified: "Подтверждено",
  unknown: "Нет ответа",
  changed: "Есть изменения",
  rejected: "Остановлено",
};
export const terminal = {
  cancelled: "Запрос отменён",
  expired: "Время запроса истекло",
  declined: "Второй компьютер отклонил запрос",
  changed: "Папка или состав обмена изменились",
};
type Step = keyof typeof steps;
type Outcome = { node_id: string; action: Step; status: keyof typeof attempts };
export type Plan = {
  control_requested?: boolean;
  control_agreed?: boolean;
  control_agents?: string[];
  phase:
    | "waiting"
    | "review"
    | "applying"
    | "pending"
    | "verified"
    | keyof typeof terminal;
  operation: string;
  source_node_id: string;
  target_node_id: string;
  agent_id: string;
  syncthing_folder_id: string;
  label: string;
  peer: string;
  peer_id: string;
  path: string;
  mode: "sendreceive" | "sendonly";
  others: string[];
  source: "empty" | "nonempty" | "configured";
  target: "empty" | "nonempty" | "configured" | null;
  confirmation: string | null;
  steps: Step[];
  peer_steps: Step[];
  outcomes: Outcome[];
  expires: number;
};
export type ShareState =
  | { phase: "idle"; source_node_id: string | null; control_agents?: string[]; control_folders?: string[] }
  | Plan;
export type ShareAction =
  | { action: "start"; agent: string; folder?: string; control?: true }
  | { action: "apply"; operation: string; confirmation: string }
  | { action: "cancel"; operation: string };

const uuid = (value: unknown) =>
  typeof value === "string" &&
  /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(value);
const directories = ["empty", "nonempty", "configured"];
const isList = (value: unknown): value is string[] =>
  Array.isArray(value) && value.every((item) => typeof item === "string");

export function shareResponse(value: unknown): ShareState {
  const data = value as ShareState;
  if (data?.control_agents !== undefined &&
      (!isList(data.control_agents) || !data.control_agents.every(uuid)))
    throw new ProviderError("Не удалось проверить регистрации устройств.", "invalid_response");
  if (data?.phase === "idle") {
    if ((data.control_folders === undefined ||
        (isList(data.control_folders) && data.control_folders.every(uuid))) &&
        (data.source_node_id === null || uuid(data.source_node_id))) return data;
  } else if (
    data &&
    (data.control_requested === undefined || typeof data.control_requested === "boolean") &&
    (data.control_agreed === undefined || typeof data.control_agreed === "boolean") &&
    (!data.control_agreed || data.control_requested === true) &&
    typeof data.phase === "string" &&
    [
      "waiting",
      "review",
      "applying",
      "pending",
      "verified",
      ...Object.keys(terminal),
    ].includes(data.phase) &&
    [
      data.operation,
      data.agent_id,
      data.source_node_id,
      data.target_node_id,
    ].every(uuid) &&
    data.source_node_id !== data.target_node_id &&
    [
      data.label,
      data.peer,
      data.peer_id,
      data.path,
      data.syncthing_folder_id,
    ].every((field) => typeof field === "string" && field.trim()) &&
    (data.mode === "sendreceive" || data.mode === "sendonly") &&
    Number.isInteger(data.expires) &&
    data.expires >= 0 &&
    isList(data.others) &&
    directories.includes(data.source) &&
    (data.target === null
      ? data.phase === "waiting" || Object.hasOwn(terminal, data.phase)
      : directories.includes(data.target)) &&
    (["review", "pending"].includes(data.phase)
      ? uuid(data.confirmation)
      : data.confirmation === null) &&
    [data.steps, data.peer_steps].every(
      (items) =>
        isList(items) &&
        new Set(items).size === items.length &&
        items.every((step) => Object.hasOwn(steps, step)),
    ) &&
    Array.isArray(data.outcomes) &&
    data.outcomes.every(
      (item) =>
        item &&
        Object.hasOwn(attempts, item.status) &&
        (item.node_id === data.source_node_id
          ? data.steps.includes(item.action)
          : item.node_id === data.target_node_id &&
            data.peer_steps.includes(item.action)),
    ) &&
    new Set(data.outcomes.map((item) => item.node_id + item.action)).size ===
      data.outcomes.length &&
    (data.phase !== "verified" ||
      (data.outcomes.length === data.steps.length + data.peer_steps.length &&
        data.outcomes.every((item) => item.status === "verified")))
  )
    return data;
  throw new ProviderError(
    "Не удалось проверить план обмена. Откройте актуальный комплект SCC.",
    "invalid_response",
  );
}

// A stopped share alone does not establish a revocation. Check the exact
// registration on the selected node, even when another device has the same name.
export function cancelledAccess(agent: DeviceAgent, id: string, node: string) {
  if (!uuid(id) || !uuid(node) || agent?.agent_id !== id || agent.node_id !== node)
    return "unknown";
  if (agent.status === "revoked") return "revoked";
  return ["offline", "online", "invited", "pending", "expired"].includes(agent.status)
    ? "other"
    : "unknown";
}

export function eligible(agent: DeviceAgent, controlled?: string[]) {
  return (
    agent.node_id &&
    agent.status === "online" &&
    agent.observation_fresh === true &&
    (!agent.folders.some((folder) => folder.allow_files || folder.allow_pause) ||
      controlled?.includes(agent.agent_id))
  );
}

// Resolve each registry copy independently. Neither label nor Folder ID proves linkage.
export async function confirmedCopy(
  provider: ApiProvider,
  plan: Plan,
  signal: AbortSignal,
) {
  if (plan.phase !== "verified") return;
  const [agents, source, target] = await Promise.all([
    provider.listAgents(signal),
    provider.listFolders(plan.source_node_id, signal),
    provider.listFolders(plan.target_node_id, signal),
  ]);
  const agent = agents.find(
    (row) =>
      row.agent_id === plan.agent_id && row.node_id === plan.target_node_id,
  );
  if (
    !agent ||
    !eligible(agent, plan.control_agents) ||
    !agent.observation?.folders.some(
      (row) => row.folder_id === plan.syncthing_folder_id,
    )
  )
    return;
  function find(items: Folder[], node: string) {
    const matches = items.filter(
      (item) =>
        item.node_id === node &&
        uuid(item.id) &&
        item.present === true &&
        item.is_stale === false &&
        !!item.config_observed_at &&
        Number.isFinite(Date.parse(item.config_observed_at)) &&
        item.syncthing_folder_id === plan.syncthing_folder_id,
    );
    return matches.length === 1 ? matches[0] : undefined;
  }
  const left = find(source, plan.source_node_id),
    right = find(target, plan.target_node_id);
  if (!left || !right || left.id === right.id) return;
  const topology = await provider.getTopology(left);
  const fresh = topology.participants.filter(
    (p) =>
      p.present === true &&
      p.is_stale === false &&
      p.api_status === "ok" &&
      !!p.topology_observed_at &&
      Number.isFinite(Date.parse(p.topology_observed_at)),
  );
  if (
    fresh.some((p) => p.relationship === "anchor" && p.folder_id === left.id) &&
    fresh.some(
      (p) =>
        p.relationship === "confirmed" &&
        p.node_id === right.node_id &&
        p.device_id === agent.device_id &&
        p.folder_id === right.id,
    )
  )
    return left;
}
