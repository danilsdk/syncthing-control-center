import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Icon } from "../icons";
import { gatewayFilesPath, PageLink } from "../navigation";
import { isProviderError, type ApiProvider } from "../provider";
import type { Folder, FolderTopology, StorageMode, StorageSettings } from "../types";
import { ResourceNotice, useResource, type OnFailure } from "../ui";
import { agentCanTransfer, browserUnavailable, endpoint, probeDevice } from "./direct-connection";
import "./storage.css";

export const storageLabels: Record<StorageMode, string> = {
  server_copy: "Копия на VPS",
  device_only: "Только на устройствах",
};

export function FolderStorage({ folder, provider, serverDeviceId, topology, legacyAvailable, revision, onFailure }: {
  folder: Folder;
  provider: ApiProvider;
  serverDeviceId?: string | null;
  topology?: FolderTopology;
  legacyAvailable: boolean;
  revision: number;
  onFailure: OnFailure;
}) {
  const [editing, setEditing] = useState(false);
  const [reload, setReload] = useState(0);
  const refresh = useCallback(() => setReload((count) => count + 1), []);
  const load = useCallback((signal: AbortSignal) => provider.storageMode(folder.id, signal), [provider, folder.id]);
  const resource = useResource(load, revision + reload, onFailure, true);
  const mode = resource.data;
  return (
    <section className="panel storage-panel">
      <h2>Хранение файлов</h2>
      <p>{mode ? storageLabels[mode.mode] : resource.loading ? "Проверяем режим…" : "Режим хранения неизвестен."}</p>
      {mode?.mode === "server_copy" && !mode.server_copy_configured && <p>Файловый шлюз для этой копии пока не настроен.</p>}
      {resource.error && <p role="status">{resource.error}</p>}
      <div className="storage-actions">
        {((mode?.mode === "device_only") || (mode ? mode.server_copy_configured : legacyAvailable)) && (
          <PageLink className="quiet" to={gatewayFilesPath(folder.id)}>
            <Icon name="docs" /> {mode?.mode === "device_only" ? "Файлы на устройствах" : "Каталог копии на VPS"}
          </PageLink>
        )}
        {mode && <button className="btn" aria-expanded={editing} type="button" onClick={() => setEditing(!editing)}>Настроить хранение</button>}
        {resource.error && <button className="btn" type="button" onClick={refresh}>Перечитать режим</button>}
      </div>
      {editing && mode && (
        <StorageEditor key={mode.revision} folder={folder} current={mode} provider={provider}
          serverDeviceId={mode.server_copy_configured ? serverDeviceId : undefined} topology={topology} onFailure={onFailure}
          onRefresh={refresh} onClose={() => setEditing(false)} />
      )}
    </section>
  );
}

function StorageEditor({ folder, current, provider, serverDeviceId, topology, onFailure, onRefresh, onClose }: {
  folder: Folder;
  current: StorageSettings;
  provider: ApiProvider;
  serverDeviceId?: string | null;
  onFailure: OnFailure;
  topology?: FolderTopology;
  onRefresh: () => void;
  onClose: () => void;
}) {
  const [mode, setMode] = useState<StorageMode>(current.server_copy_configured ? current.mode : "device_only");
  const [members, setMembers] = useState(() => new Map(current.members.map((member) => [member.agent_id, member.browser_origin ?? ""])));
  const [source, setSource] = useState(current.source_agent_id ?? "");
  const [reachable, setReachable] = useState(new Map<string, string>());
  const [confirmed, setConfirmed] = useState(false);
  const [probing, setProbing] = useState(false);
  const [tested, setTested] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const lifetime = useRef<AbortController>(null);
  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    return () => controller.abort();
  }, []);
  const refreshAgents = useCallback(() => setRevision((value) => value + 1), []);
  const loadAgents = useCallback((signal: AbortSignal) => provider.listAgents(signal), [provider]);
  const agents = useResource(loadAgents, revision, onFailure, true);
  useEffect(() => {
    if (agents.loading) return;
    const timer = setTimeout(refreshAgents, 8000);
    return () => clearTimeout(timer);
  }, [agents.loading, refreshAgents]);

  const eligible = agents.data?.filter((item) => item.device_id !== serverDeviceId &&
    ["online", "offline"].includes(item.status) &&
    item.folders.some((policy) => policy.folder_id === folder.syncthing_folder_id && policy.allow_files)) ?? [];
  const transferMembers = eligible.filter((item) => members.has(item.agent_id) && agentCanTransfer(item, folder.syncthing_folder_id));
  const sources = transferMembers.filter((item) => {
    const address = members.get(item.agent_id);
    return address && reachable.get(item.agent_id) === address.trim();
  });
  const localOnly = [...members.values()].every((address) => !address.trim());
  const local = eligible.filter((item) => members.has(item.agent_id) && item.status === "online" &&
    item.observation_fresh && item.observation?.folders.some((row) =>
      row.folder_id === folder.syncthing_folder_id && row.can_verify_files));
  const selectedSource = localOnly ? local.find((item) => item.agent_id === source) ?? local[0]
    : sources.find((item) => item.agent_id === source);
  const invalidMembers = [...members].some(([id, address]) =>
    !eligible.some((item) => item.agent_id === id) || (!!address.trim() && !endpoint(address.trim())));
  const origins = [...members.values()].map((address) => address.trim()).filter(Boolean);
  const duplicateOrigin = new Set(origins).size !== origins.length;
  const valid = mode === "server_copy" ? current.server_copy_configured :
    !!selectedSource && !invalidMembers && !duplicateOrigin && members.size <= 20;

  function updateMember(id: string, address: string | null) {
    const next = new Map(members);
    if (address === null) next.delete(id);
    else next.set(id, address);
    setMembers(next);
    const checked = new Map(reachable);
    checked.delete(id);
    setReachable(checked);
    if (source === id) setSource("");
    setConfirmed(false);
    setTested(false);
  }

  async function checkSources() {
    const signal = lifetime.current?.signal;
    if (!signal || probing) return;
    setProbing(true);
    setConfirmed(false);
    const checks = await Promise.all(transferMembers.map(async (agent) => {
      const address = members.get(agent.agent_id)?.trim() ?? "";
      return await probeDevice(address, agent.device_id, signal) ? [agent.agent_id, address] as const : null;
    }));
    if (signal.aborted) return;
    setReachable(new Map(checks.filter((entry) => entry !== null)));
    setTested(true);
    setProbing(false);
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const signal = lifetime.current?.signal;
    if (busy || !valid || !confirmed || !signal || signal.aborted) return;
    setBusy(true);
    setError("");
    try {
      if (mode === "device_only" && selectedSource && !localOnly &&
          !await probeDevice(members.get(selectedSource.agent_id)!.trim(), selectedSource.device_id, signal)) {
        setReachable(new Map());
        setConfirmed(false);
        throw new Error(browserUnavailable);
      }
      await provider.changeStorage(folder.id, {
        mode,
        expected_revision: current.revision,
        confirm: true,
        source_agent_id: mode === "device_only" ? selectedSource!.agent_id : null,
        members: mode === "device_only"
          ? [...members].map(([agent_id, address]) => ({ agent_id, browser_origin: address.trim() || null }))
          : [],
      }, signal);
      if (!signal.aborted) {
        onRefresh();
        onClose();
      }
    } catch (reason) {
      if (signal.aborted) return;
      onFailure(reason);
      if (isProviderError(reason) && reason.code === "storage_confirmation_required") {
        setConfirmed(false);
        onRefresh();
      }
      setError(reason instanceof Error ? reason.message : "Не удалось изменить режим.");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  return (
    <form onSubmit={(event) => void save(event)}>
      <fieldset className="storage-fields" disabled={busy || probing}>
        <legend>Настройки папки</legend>
        <label>Режим хранения
          <select value={mode} onChange={(event) => {
            setMode(event.target.value as StorageMode);
            setConfirmed(false);
          }}>
            <option value="server_copy" disabled={!current.server_copy_configured}>{storageLabels.server_copy}</option>
            <option value="device_only">{storageLabels.device_only}</option>
          </select>
        </label>
        {mode === "device_only" ? (
          <>
            <p>Syncthing передаёт файлы между выбранными устройствами. Центр хранит метаданные. Для контроля обычных файлов оставьте адреса браузера пустыми.</p>
            {current.must_detach_server_copy && <p>Перед переключением удалите папку из конфигурации Syncthing на VPS и исключите VPS из группы обмена. При сохранении сервер проверит отсоединение.</p>}
            <ResourceNotice resource={agents} onRetry={refreshAgents} />
            <strong>Участники обмена</strong>
            {!eligible.length && !agents.loading && !agents.error && <p>Для этой папки нет подтверждённых локальных служб с файловым доступом.</p>}
            {eligible.map((agent) => (
              <div key={agent.agent_id}>
                <label className="file-consent">
                  <input type="checkbox" checked={members.has(agent.agent_id)}
                    onChange={(event) => updateMember(agent.agent_id, event.target.checked ? "" : null)} />
                  {agent.display_name} · {agent.device_id}
                </label>
                {members.has(agent.agent_id) && (
                  <label>Адрес службы для браузера · {agent.display_name}
                    <input type="url" value={members.get(agent.agent_id)}
                      placeholder="https://computer.example:9443"
                      onChange={(event) => updateMember(agent.agent_id, event.target.value)} />
                  </label>
                )}
              </div>
            ))}
            {[...members.keys()].filter((id) => !eligible.some((agent) => agent.agent_id === id)).map((id) => (
              <label className="file-consent" key={id}>
                <input type="checkbox" checked onChange={() => updateMember(id, null)} />
                Регистрация {id} больше недоступна для этой папки
              </label>
            ))}
            {localOnly ? (
              <p role="status">{selectedSource ?
                "Контроль без веб-загрузки. Службы проверят разрешённые папки автоматически." :
                "Выберите компьютер с активной службой и разрешением на сверку файлов."}</p>
            ) : <>
              <button type="button" className="btn" disabled={!transferMembers.some((agent) => endpoint(members.get(agent.agent_id)?.trim() ?? ""))}
                onClick={() => void checkSources()}>{probing ? "Проверяем связь…" : "Проверить доступ из браузера"}</button>
              <label>Источник загрузки
                <select value={selectedSource?.agent_id ?? ""} onChange={(event) => {
                  setSource(event.target.value);
                  setConfirmed(false);
                }}>
                  <option value="">Выберите компьютер</option>
                  {sources.map((agent) => <option key={agent.agent_id} value={agent.agent_id}>{agent.display_name}</option>)}
                </select>
              </label>
              {!sources.length && (
                <p role="status">{tested ? browserUnavailable :
                  "Для выбора источника отметьте компьютер со свежим наблюдением и настроенной передачей, укажите HTTPS-адрес службы и проверьте доступ из браузера."}</p>
              )}
            </>}
            {invalidMembers && <p>Проверьте выбранные регистрации и HTTPS-адреса. Адрес указывают без пути и завершающего слеша.</p>}
            {duplicateOrigin && <p>Для каждого компьютера укажите отдельный адрес.</p>}
            {members.size > 20 && <p>Выберите не более 20 компьютеров.</p>}
          </>
        ) : (
          <>
            <p>Новые файлы сохраняются на настроенном VPS. Получатели определяются конфигурацией Syncthing серверной папки. При возврате проверьте и восстановите её на VPS.</p>
            <strong>Участники по наблюдению Syncthing</strong>
            {topology?.participants.some((peer) => peer.relationship !== "anchor") ? (
              <ul>{topology.participants.filter((peer) => peer.relationship !== "anchor").map((peer, index) => (
                <li key={peer.device_id ?? index}>
                  {peer.display_name ?? peer.device_id ?? "Неизвестное устройство"}
                  {(peer.is_stale || peer.relationship !== "confirmed") && " · Связь требует проверки"}
                </li>
              ))}</ul>
            ) : <p>Участники серверного обмена пока не подтверждены.</p>}
          </>
        )}
        <p>Изменение настроек аннулирует старые разрешения и отключает правило для новых файлов. При смене режима текущие версии переходят в архив. Переход на устройства отменяет незавершённые серверные загрузки. Уже записанные файлы, включая прежнюю копию на VPS, останутся на дисках.</p>
        <label className="file-consent">
          <input type="checkbox" checked={confirmed} disabled={!valid} onChange={(event) => setConfirmed(event.target.checked)} />
          Подтверждаю место хранения и показанный состав обмена
        </label>
        <div className="file-queue-actions">
          <button type="submit" className="btn primary" disabled={!valid || !confirmed}>Сохранить настройки хранения</button>
          <button type="button" className="btn" onClick={onClose}>Отмена</button>
        </div>
      </fieldset>
      {error && <p role="alert">{error}</p>}
    </form>
  );
}
