import { useCallback, useEffect, useRef, useState } from "react";
import { DeadlineSummary } from "../deliveries/deadlines";
import { DeliveryDetails } from "../deliveries/details";
import { ControlRule } from "../deliveries/ControlRule";
import { localTime } from "../deliveries/localTime";
import { readiness, Readiness, useInventory } from "../deliveries/readiness";
import { useDeliveryHistory } from "../deliveries/history";
import { CopyChecks, DeviceFiles } from "../desktop/files/DeviceFiles";
import { LocalImport } from "../desktop/files/LocalImport";
import type { WorkspaceData } from "../folders";
import { folderName, folderPath, useSettings } from "../identity";
import { PageLink, useQueryUpdate, useRoute } from "../navigation";
import type { ApiProvider } from "../provider";
import { agentCanTransfer, browserUnavailable, probeDevice, transfer } from "../storage/direct-connection";
import type { DeliveryVersion, StorageSettings, TransferTicket } from "../types";
import { ResourceNotice, useResource } from "../ui";
import { ACCEPT, digest, MAX_SIZE, sizeLabel } from "./transfer";
import "../storage/storage.css";

type Target = { deviceId: string; origin: string };
type Upload = { file: File; ticket: TransferTicket };

export function DirectFiles({ folderId, provider, folders, revision, onFailure, storage }: WorkspaceData & {
  folderId: string;
  provider: ApiProvider;
  storage: StorageSettings;
}) {
  const folder = folders.find((item) => item.id === folderId);
  const prefs = useSettings();
  const { query } = useRoute();
  const setQuery = useQueryUpdate();
  const versionId = query.get("version");
  const showArchive = query.get("archive") === "1";
  const search = query.get("search") ?? "";
  const { history, refreshHistory, moreHistory } = useDeliveryHistory(provider, folderId, revision, onFailure, "direct");
  const load = useCallback((signal: AbortSignal) => provider.listAgents(signal), [provider]);
  const [agentRefresh, setAgentRefresh] = useState(0);
  const refreshAgents = useCallback(() => setAgentRefresh((count) => count + 1), []);
  const agents = useResource(load, revision + agentRefresh, onFailure, true);
  useEffect(() => {
    if (agents.loading) return;
    const timer = setTimeout(refreshAgents, 8000);
    return () => clearTimeout(timer);
  }, [agents.loading, refreshAgents]);

  const { inventory, now } = useInventory(provider, folderId, revision + agentRefresh, onFailure);
  const evidence = { folderId: folder?.syncthing_folder_id ?? "", storage, agents: agents.data, scans: inventory.data, now };
  const uploadEnabled = storage.members.some((item) => item.agent_id === storage.source_agent_id && item.browser_origin);
  const deviceNames = new Map(agents.data?.map((agent) => [agent.device_id, agent.display_name]));
  const targets = new Map<string, Target>();
  const memberDevices: string[] = [];
  for (const member of storage.members) {
    const agent = agents.data?.find((row) => row.agent_id === member.agent_id);
    if (!agent) continue;
    memberDevices.push(agent.device_id);
    if (folder && member.browser_origin && agentCanTransfer(agent, folder.syncthing_folder_id))
      targets.set(member.agent_id, { deviceId: agent.device_id, origin: member.browser_origin });
  }
  const source = targets.get(storage.source_agent_id ?? "");
  const version = history.data?.items.find((item) => item.id === versionId);
  const visible = history.data?.items.filter((item) =>
    (showArchive || !item.ended_at) && item.filename.toLocaleLowerCase("ru").includes(search.trim().toLocaleLowerCase("ru")),
  );
  const desktop = provider.desktop;
  function copies(item: DeliveryVersion) {
    if (desktop && (!item.evidence_supported || !folder?.present || folder.is_stale || item.ended_at !== null))
      return { checked: new Set<string>(), safe: false };
    return readiness(item, evidence);
  }
  const summary = version && copies(version);
  const currentCopies = summary?.checked;
  const downloadTargets = version?.source === "web" && version.ended_at === null ?
    [...targets.values()].filter((target) => currentCopies?.has(target.deviceId)) : [];
  function openVersion(id: string) {
    setQuery({ version: id, file: undefined, sha256: undefined, filename: undefined });
  }

  return (
    <div className="file-browser">
      <div className="file-location">
        <PageLink to={folder ? folderPath(folder) : "/folders"}>{folder ? folderName(folder, prefs) : "К папкам"}</PageLink>
      </div>
      {desktop ? <>
        <DeviceFiles {...evidence} />
        {folder?.present && !folder.is_stale && provider.currentUser &&
          (provider.currentUser.role === undefined || provider.currentUser.role === "administrator") &&
          <LocalImport key={folderId + "/" + storage.revision} provider={provider} copy={folderId}
            agents={agents.data} folderId={folder.syncthing_folder_id} storage={storage}
            versions={history.data?.items} refresh={refreshHistory} onOpen={openVersion} checks={copies} />}
        <ResourceNotice resource={agents} onRetry={refreshAgents} />
      </> : <section className="file-scope storage-panel">
        <h2>Только на устройствах</h2>
        <p>Файлы остаются на компьютерах. Центр получает сведения о версиях и проверках.</p>
        {uploadEnabled ? <p>Источник загрузки · {agents.data?.find((row) => row.agent_id === storage.source_agent_id)?.display_name ?? "Нет данных о службе"}</p> :
          <p>Веб-загрузка отключена. Служба автоматически обнаружит файлы в корне папки, если на компьютере разрешён контроль.</p>}
        <h3>Участники обмена</h3>
        <ul>{storage.members.map((member) => {
          const agent = agents.data?.find((row) => row.agent_id === member.agent_id);
          return <li key={member.agent_id}>
            {agent?.display_name ?? member.agent_id}
            {agent?.status === "revoked" ? " · Доступ службы отозван" :
              targets.has(member.agent_id) ? " · Настроен адрес браузера" : " · Браузерная передача недоступна"}
          </li>;
        })}</ul>
        <p>На телефоне без локальной службы нельзя сверить свою копию. Загрузка и скачивание в браузере доступны, если он видит подходящий компьютер.</p>
        <ResourceNotice resource={agents} onRetry={refreshAgents} />
        {source ? (
          <DirectUpload key={JSON.stringify(source)} target={source} provider={provider} folderId={folderId}
            onFailure={onFailure} onOpen={(id) => { openVersion(id); refreshHistory(); }} onRefresh={refreshHistory} />
        ) : uploadEnabled && !agents.loading && (
          <p role="status">Источник загрузки недоступен. Проверьте подключение и файловый доступ локальной службы в настройках папки.</p>
        )}
      </section>}
      <ControlRule key={folderId + "/" + storage.revision} folderId={folderId} provider={provider} storage={storage}
        agents={agents.data} revision={revision} onFailure={onFailure} />
      {inventory.error && <p role="status">Нет свежих данных обхода. Службы проверятся повторно автоматически.</p>}
      {inventory.data?.devices.some((scan) => ["unknown", "unavailable"].includes(scan.status)) &&
        <p>Для части устройств нет данных обхода. Проверьте подключение и разрешение на контроль папки.</p>}
      {inventory.data?.devices.some((scan) => scan.status === "initial" || scan.pending.length > 0) &&
        <p>Служба ждёт завершения записи файлов. Проверка продолжится автоматически.</p>}
      {inventory.data?.devices.some((scan) => scan.status === "limit") &&
        <p>Превышен лимит обхода папки. Проверьте количество и объём файлов.</p>}
      {inventory.data?.conflicts.map((name) => <p role="status" key={name}>Различаются копии · {name}</p>)}
      <ResourceNotice resource={history} onRetry={refreshHistory} />
      {!history.error && <DeadlineSummary summary={history.data?.summary} />}
      {history.data && (
        <div className="file-grid">
          <section className="file-list">
            <h2>Версии файлов</h2>
            <label className="file-search">Поиск по имени
              <input type="search" value={search} onChange={(event) => setQuery({ search: event.target.value })} />
            </label>
            <button type="button" className="btn" aria-pressed={showArchive}
              onClick={() => setQuery({ archive: showArchive ? undefined : "1" })}>Архивные версии</button>
            {visible?.length === 0 && <p>{search ? "По этому запросу версий нет." : "Версий пока нет."}</p>}
            {visible?.map((item) => (
              <button type="button" className="file-row" key={item.id} aria-pressed={item.id === versionId}
                onClick={() => openVersion(item.id)}>
                <span>{item.filename}<small>{sizeLabel(item.size)} · {localTime(item.discovered_at)}</small>
                  {!item.ended_at && <small>{item.source === "local" ? "Из папки" : "Из панели"} · Сверено копий · {copies(item).checked.size}</small>}
                  {item.ended_at && <small>Архивная версия</small>}
                </span>
              </button>
            ))}
            {history.data.more && <button type="button" className="btn" disabled={history.loading} onClick={moreHistory}>Загрузить ещё версии</button>}
          </section>
          {version ? (
            <section className="file-copy">
              <h2>{version.filename}</h2>
              {!version.ended_at && (desktop && summary ?
                <CopyChecks version={version} {...evidence} checked={summary.checked} safe={summary.safe} /> :
                <Readiness version={version} evidence={evidence} />)}
              {version.ended_at ? <p>Содержимое архивной версии недоступно.</p> :
                desktop ? <p>{currentCopies?.size ? "Откройте файл в папке на устройстве с подтверждённой копией." :
                  "Дождитесь проверки копии перед открытием файла."}</p> :
                version.source === "local" ? <p>Эта версия обнаружена на диске. Откройте её в папке на устройстве.</p> :
                <DirectDownload key={version.id} version={version} targets={downloadTargets} names={deviceNames}
                  provider={provider} folderId={folderId} onFailure={onFailure} />}
              <details><summary>SHA-256 версии</summary><code>{version.sha256}</code></details>
              <DeliveryDetails key={version.id} version={version} direct currentCopies={currentCopies} deviceNames={deviceNames}
                configuredPeers={agents.data ? memberDevices : undefined} folderId={folderId} provider={provider}
                onFailure={onFailure} onRefresh={refreshHistory} onOpenVersion={openVersion} />
            </section>
          ) : <section className="file-empty"><h2>{versionId ? "Эта версия недоступна" : "Выберите версию файла"}</h2></section>}
        </div>
      )}
    </div>
  );
}

function useOperation(onFailure: WorkspaceData["onFailure"]) {
  const controller = useRef<AbortController>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => () => controller.current?.abort(), []);
  async function run(task: (signal: AbortSignal) => Promise<void>) {
    if (controller.current) return;
    const active = new AbortController();
    controller.current = active;
    setBusy(true);
    setError("");
    try {
      await task(active.signal);
    } catch (reason) {
      if (!active.signal.aborted) {
        onFailure(reason);
        setError(reason instanceof Error ? reason.message : "Передачу не удалось подтвердить.");
      }
    } finally {
      controller.current = null;
      if (!active.signal.aborted) setBusy(false);
    }
  }
  return { busy, error, setError, run };
}

function DirectUpload({ target, provider, folderId, onFailure, onOpen, onRefresh }: {
  target: Target;
  provider: ApiProvider;
  folderId: string;
  onFailure: WorkspaceData["onFailure"];
  onOpen: (id: string) => void;
  onRefresh: () => void;
}) {
  const { busy, error, setError, run } = useOperation(onFailure);
  const [reachable, setReachable] = useState(false);
  const [pending, setPending] = useState<Upload>();
  const [written, setWritten] = useState("");
  const input = useRef<HTMLInputElement>(null);

  async function send(file: File, reuse?: TransferTicket) {
    if (!file.size || file.size > MAX_SIZE || !ACCEPT.split(",").some((ext) => file.name.toLowerCase().endsWith(ext))) {
      setError("Выберите непустое фото, PDF или TXT размером до 15 МБ.");
      return;
    }
    setWritten("");
    await run(async (signal) => {
      if (reuse && Date.parse(reuse.expires_at) <= Date.now()) {
        setPending(undefined);
        onRefresh();
        throw new Error("Срок разрешения истёк. Проверьте историю перед новой загрузкой.");
      }
      const ticket = reuse ?? await provider.directUpload(folderId, {
        name: file.name, size: file.size, sha256: await digest(await file.arrayBuffer()),
      }, signal);
      if (signal.aborted) return;
      setPending({ file, ticket });
      try {
        await transfer(ticket, { ...target, method: "PUT" }, signal, file);
      } finally {
        if (!signal.aborted) onRefresh();
      }
      if (!signal.aborted) {
        setPending(undefined);
        setWritten(file.name);
        onOpen(ticket.version_id);
      }
    });
  }

  return (
    <div className="storage-fields">
      <div className="storage-actions">
        <button type="button" className="btn" disabled={busy} onClick={() => void run(async (signal) => {
          const available = await probeDevice(target.origin, target.deviceId, signal);
          if (signal.aborted) return;
          setReachable(available);
          if (!available) throw new Error(browserUnavailable);
        })}>Проверить связь с источником</button>
        <input ref={input} hidden type="file" accept={ACCEPT} aria-label="Файл для прямой загрузки"
          onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (file && reachable && !pending) void send(file);
          }} />
        <button type="button" className="btn primary" disabled={!reachable || busy || !!pending}
          onClick={() => input.current?.click()}>Выбрать файл для прямой загрузки</button>
      </div>
      {busy && <p role="status">Операция выполняется…</p>}
      {error && <p role="alert">{error}</p>}
      {written && <p role="status">Источник подтвердил запись файла {written}.</p>}
      {pending && !busy && (
        <div>
          <p>Запись ещё не подтверждена. Повтор использует то же разрешение для файла {pending.file.name}.</p>
          <div className="storage-actions">
            <button type="button" className="btn" onClick={() => void send(pending.file, pending.ticket)}>Повторить отправку</button>
            <button type="button" className="btn" onClick={() => { setPending(undefined); onRefresh(); }}>Закрыть попытку</button>
          </div>
        </div>
      )}
    </div>
  );
}

function DirectDownload({ version, targets, names, provider, folderId, onFailure }: {
  version: DeliveryVersion;
  targets: Target[];
  names: Map<string, string>;
  provider: ApiProvider;
  folderId: string;
  onFailure: WorkspaceData["onFailure"];
}) {
  const { busy, error, run } = useOperation(onFailure);
  const [selected, setSelected] = useState("");
  const target = targets.find((item) => item.deviceId === selected);
  async function download(from: Target, signal: AbortSignal) {
    const ticket = await provider.directDownload(folderId, version.id, from.deviceId, signal);
    const response = await transfer(ticket, { ...from, method: "GET", versionId: version.id }, signal);
    const bytes = await response.arrayBuffer();
    if (bytes.byteLength !== version.size || await digest(bytes) !== version.sha256)
      throw new Error("Размер или SHA-256 скачанной копии изменились. Обновите историю.");
    if (signal.aborted) return;
    const url = URL.createObjectURL(new Blob([bytes], { type: "application/octet-stream" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = version.filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return targets.length ? (
    <div className="storage-fields">
      <label>Скачать с устройства
        <select value={target?.deviceId ?? ""} disabled={busy} onChange={(event) => setSelected(event.target.value)}>
          <option value="">Выберите компьютер с актуальной сверкой</option>
          {targets.map(({ deviceId }) => <option key={deviceId} value={deviceId}>{names.get(deviceId) ?? deviceId}</option>)}
        </select>
      </label>
      <button type="button" className="btn" disabled={!target || busy} onClick={() => {
        if (target) void run((signal) => download(target, signal));
      }}>{busy ? "Скачиваем…" : "Скачать напрямую"}</button>
      {error && <p role="alert">{error}</p>}
    </div>
  ) : <p>Нет доступного через браузер компьютера с актуальной сверкой этой версии.</p>;
}
