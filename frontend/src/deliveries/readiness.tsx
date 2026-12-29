import { useCallback, useEffect, useState } from "react";
import { localTime } from "./localTime";
import { folderName, folderPath, useSettings } from "../identity";
import { gatewayFilesPath, PageLink } from "../navigation";
import type { ApiProvider } from "../provider";
import type { DeliveryVersion, DeviceAgent, Folder, InventoryView, Node, StorageSettings } from "../types";
import { ResourceNotice, useResource, type OnFailure } from "../ui";
import { hasCurrentContentCheck } from "./details";
import { useDeliveryHistory } from "./history";
import "../storage/storage.css";

type Context = {
  folder: Folder;
  provider: ApiProvider;
  onFailure: OnFailure;
  revision: number;
};

export function useInventory(provider: ApiProvider, folderId: string, revision: number, onFailure: OnFailure) {
  const read = useCallback((signal: AbortSignal) => provider.inventory(folderId, signal), [provider, folderId]);
  const inventory = useResource(read, revision, onFailure, true);
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 2000);
    return () => clearInterval(timer);
  }, []);
  return { inventory, now: Math.max(now, Date.now()) };
}

type Evidence = {
  folderId: string;
  storage: StorageSettings;
  agents?: DeviceAgent[];
  scans?: InventoryView;
  now: number;
};

export function readiness(version: DeliveryVersion, { folderId, storage, agents, scans, now }: Evidence) {
  const recent = (when?: string | null) => {
    const age = when ? now - Date.parse(when) : NaN;
    return age >= 0 && age < 45_000;
  };
  const conflict = scans?.conflicts.includes(version.filename);
  const checked = new Set<string>();
  const required: string[] = [];
  const available: string[] = [];
  const help: string[] = [];
  let incomplete = !scans || !agents || !version.evidence_supported || !storage.members.length;
  const ids = new Set(storage.members.map((member) => member.agent_id));
  const members = agents?.filter((item) => ids.has(item.agent_id)) ?? [];
  if (members.length !== ids.size || members.some((m) =>
    !version.recipients.some((r) => r.device_id === m.device_id))) incomplete = true;

  for (const recipient of version.recipients) {
    const agent = members.find((item) => item.device_id === recipient.device_id);
    const name = agent?.display_name || recipient.device_id;
    if (recipient.required) required.push(name);
    const scan = scans?.devices.find((item) => item.agent_id === agent?.agent_id);
    const check = recipient.content_check;
    let reason = "";
    if (!agent || agent.status === "revoked" ||
        !agent.folders.some((row) => row.folder_id === folderId && row.allow_files)) reason = "проверьте доступ";
    else if (agent.status === "offline" || recipient.state === "offline") reason = "нет связи";
    else if (agent.status !== "online" || !agent.observation_fresh || !recent(agent.last_observed_at) ||
        !agent.observation?.folders.some((row) => row.folder_id === folderId && row.can_verify_files))
      reason = "нет свежих данных службы";
    else if (conflict) reason = "копии различаются";
    else if (scan?.pending.includes(version.filename)) reason = "файл меняется";
    else if (check?.result === "mismatch") reason = "байты не совпали";
    else if (!hasCurrentContentCheck(version, recipient) || !recent(check?.checked_at) || !recent(check?.verified_at))
      reason = "ожидается сверка байтов";
    const scanned = scan && recent(scan.observed_at) && ["complete", "settling"].includes(scan.status);
    if (!scanned) {
      incomplete = true;
      if (!reason && version.source === "local") reason = scan?.status === "limit" ? "превышен лимит" : "нет свежего обхода";
    }
    if (reason) help.push(name + " · " + reason);
    else if (!checked.has(recipient.device_id)) {
      checked.add(recipient.device_id);
      available.push(name);
    }
  }
  const safe = !incomplete && !help.length && checked.size >= 2 && !version.ended_at;
  return { checked, available, required, help, safe, incomplete };
}

export function Readiness({ version, evidence, compact = false }: {
  version: DeliveryVersion;
  evidence: Evidence;
  compact?: boolean;
}) {
  const { checked, available, required, help, safe, incomplete } = readiness(version, evidence);
  return (
    <div className="copy-readiness">
      <small>{version.source === "local" ? "Из папки" : "Запись из панели"} · {localTime(version.discovered_at)}</small>
      <strong>Сверено копий · {checked.size}</strong>
      {available.length > 0 && <span>Проверены · {available.join(", ")}</span>}
      <span>Обязательные устройства · {required.join(", ") || "не выбраны"}</span>
      {version.deadline_at && <span>Срок · {localTime(version.deadline_at)}
        {compact && version.deadline_missed && " · Срок пропущен"}</span>}
      {compact && version.original_result?.status === "missed" && !version.deadline_missed &&
        <span className="delivery-warning">Пропущен первоначальный срок · {localTime(version.original_result.deadline_at)}</span>}
      {help.length > 0 && <span>{help.join(" / ")}</span>}
      {incomplete && <span>Данных для вывода о доступности всех копий недостаточно.</span>}
      <span className={safe ? "copy-confirmed" : "delivery-warning"}>
        {safe ? "Для этой версии есть независимая копия. Перед выключением проверьте остальные файлы." :
          checked.size === 1 ? "Осталась одна подтверждённая копия. Оставьте включённым устройство «" + available[0] + "»." :
          "Пока оставьте источник включённым."}
      </span>
    </div>
  );
}

export function ReadinessOverview({ folders, nodes, preferred, ...context }: Omit<Context, "folder"> & {
  folders: Folder[];
  nodes: Node[];
  preferred?: string;
}) {
  const prefs = useSettings();
  const [picked, setPicked] = useState("");
  const folder = folders.find((item) => item.id === picked) ?? folders.find((item) => item.id === preferred) ?? folders[0];
  const { provider, revision, onFailure } = context;
  const [reload, setReload] = useState(0);
  const load = useCallback(async (signal: AbortSignal) =>
    ({ folderId: folder.id, config: await provider.storageMode(folder.id, signal) }), [folder.id, provider]);
  const storage = useResource(load, revision + reload, onFailure);
  const config = storage.data?.folderId === folder.id ? storage.data.config : undefined;
  return (
    <section className="panel storage-panel copy-overview">
      <h2>Копии файлов</h2>
      <label>Папка и компьютер
        <select value={folder.id} onChange={(event) => setPicked(event.target.value)}>
          {folders.map((item) => <option key={item.id} value={item.id}>
            {folderName(item, prefs)} · {nodes.find((node) => node.id === item.node_id)?.display_name ?? item.node_id} · {item.id.slice(-6)}
          </option>)}
        </select>
      </label>
      {storage.loading && <p role="status">Проверяем режим хранения…</p>}
      {storage.error && <div className="storage-actions">
        <span role="status">Режим хранения неизвестен. {storage.error}</span>
        <button type="button" className="btn" onClick={() => setReload((i) => i + 1)}>Перечитать режим</button>
      </div>}
      {config?.mode === "device_only" ?
        <Recent key={folder.id + "/" + config.revision} folder={folder} storage={config} {...context} /> :
        config && (config.server_copy_configured ?
          <PageLink to={gatewayFilesPath(folder.id)}>Версии на сервере</PageLink> :
          <PageLink to={folderPath(folder)}>Настроить хранение на устройствах</PageLink>)}
    </section>
  );
}

function Recent({ folder, provider, revision, onFailure, storage }: Context & { storage: StorageSettings }) {
  const { history, refreshHistory } = useDeliveryHistory(provider, folder.id, revision, onFailure, "direct");
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setTick((i) => i + 1), 8000);
    return () => clearInterval(timer);
  }, []);
  const load = useCallback((signal: AbortSignal) => provider.listAgents(signal), [provider]);
  const agents = useResource(load, revision + tick, onFailure, true);
  const { inventory, now } = useInventory(provider, folder.id, revision + tick, onFailure);
  const evidence = { folderId: folder.syncthing_folder_id, storage, agents: agents.data, scans: inventory.data, now };
  const versions = history.data?.items.filter((item) => !item.ended_at).slice(0, 3);
  const path = gatewayFilesPath(folder.id);
  return <>
    <ResourceNotice resource={history} onRetry={refreshHistory} />
    {versions?.length === 0 && <p>В последних записях нет активных версий.</p>}
    {!!versions?.length && <div className="recent-copies">{versions.map((version) => (
      <article key={version.id}>
        <PageLink to={path + "?version=" + encodeURIComponent(version.id)}>{version.filename}</PageLink>
        <Readiness version={version} evidence={evidence} compact />
      </article>
    ))}</div>}
    <PageLink to={path}>Все версии и контроль новых файлов →</PageLink>
  </>;
}
