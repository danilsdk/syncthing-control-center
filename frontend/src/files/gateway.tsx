import { useCallback, useEffect, useRef, useState } from "react";
import { catalogEntries, type CatalogEntry } from "../deliveries/catalog";
import { DeliveryDetails } from "../deliveries/details";
import { FileCopy } from "../files";
import type { WorkspaceData } from "../folders";
import { folderName, folderPath, useSettings } from "../identity";
import { Icon } from "../icons";
import { PageLink, useQueryUpdate, useRoute } from "../navigation";
import type { ApiProvider } from "../provider";
import type { DeliveryVersion } from "../types";
import { ResourceNotice, useResource } from "../ui";
import { recipients } from "./recipients";
import { UploadQueue } from "./upload-queue";
import { date, sizeLabel } from "./transfer";

export function GatewayFiles({
  folderId,
  provider,
  folders,
  nodes,
  revision,
  onFailure,
}: WorkspaceData & { folderId: string; provider: ApiProvider }) {
  const [reload, setReload] = useState(0);
  const [deliveryRevision, setDeliveryRevision] = useState(0);
  const [pages, setPages] = useState(1);
  const [approved, setApproved] = useState<string | null>(null);
  const refreshHistory = useCallback(() => setDeliveryRevision((count) => count + 1), []);
  const refresh = useCallback(() => {
    setReload((count) => count + 1);
    refreshHistory();
  }, [refreshHistory]);
  const load = useCallback(
    (signal: AbortSignal) => provider.gatewayCatalog(folderId, signal),
    [provider, folderId],
  );
  const readPart = useCallback(
    (id: string, offset: number, sha256: string, signal: AbortSignal) =>
      provider.gatewayFilePart(folderId, id, offset, sha256, signal),
    [provider, folderId],
  );
  const catalog = useResource(load, revision + reload, onFailure, true);
  const loadHistory = useCallback(async (signal: AbortSignal) => {
    const items = new Map<string, DeliveryVersion>();
    let total = 0;
    let offset = 0;
    for (let page = 0; page < pages; page++) {
      const result = await provider.deliveryHistory(folderId, offset, signal);
      if (!page) total = result.total;
      for (const item of result.items) items.set(item.id, item);
      offset += result.items.length;
      if (!result.items.length || offset >= total || offset > 100_000) break;
    }
    return { items: [...items.values()], more: offset < total && offset <= 100_000 };
  }, [folderId, pages, provider]);
  const history = useResource(loadHistory, revision + deliveryRevision, onFailure, true);
  useEffect(() => {
    if (history.loading || (catalog.error && !history.data)) return;
    const timer = setTimeout(refreshHistory, 12_000);
    return () => clearTimeout(timer);
  }, [catalog.error, history, refreshHistory]);
  const activeVersions = history.data?.items
    .filter((version) => !version.ended_at).map((version) => version.id).sort().join(",");
  const lastActive = useRef<string>(undefined);
  useEffect(() => {
    if (activeVersions === undefined) return;
    if (lastActive.current !== undefined && lastActive.current !== activeVersions)
      setReload((count) => count + 1);
    lastActive.current = activeVersions;
  }, [activeVersions]);
  const preferences = useSettings();
  const { query } = useRoute();
  const setQuery = useQueryUpdate();
  const search = query.get("search") ?? "";
  const nameQuery = search.trim().toLocaleLowerCase("ru");
  const selected = query.get("file");
  const sha256 = query.get("sha256");
  const selectedName = query.get("filename");
  const versionId = query.get("version");
  const showArchive = query.get("archive") === "1";
  const folder = folders.find((copy) => copy.id === folderId);
  const scope = catalog.data && recipients(catalog.data);
  const node = nodes.find((item) => item.id === (catalog.data?.topology.node_id ?? folder?.node_id));
  const source = scope?.anchor?.display_name || node?.display_name || scope?.anchor?.device_id;
  const deviceNames = new Map<string, string>();
  for (const item of nodes)
    if (item.syncthing_device_id) deviceNames.set(item.syncthing_device_id, item.display_name);
  for (const peer of scope?.peers ?? [])
    if (peer.device_id && peer.display_name) deviceNames.set(peer.device_id, peer.display_name);
  const sourceId = scope?.anchor?.device_id ?? node?.syncthing_device_id ?? undefined;
  const entries = catalogEntries(catalog.data?.items ?? [], history.data?.items ?? []);
  const items = entries.filter((entry) => showArchive || !entry.version?.ended_at);
  const visible = items.filter((item) =>
    [item.name, item.filename].some((name) => name.toLocaleLowerCase("ru").includes(nameQuery)),
  );
  const entry = entries.find((item) => versionId
    ? item.version?.id === versionId
    : item.file?.id === selected && item.sha256 === sha256 &&
      (!selectedName || item.filename === selectedName),
  );
  const file = entry?.file;
  const version = entry?.version;
  const canConfirm = !!scope?.key && !catalog.loading && !catalog.error;
  useEffect(() => {
    if (!versionId && version)
      setQuery({ version: version.id, file: undefined, sha256: undefined, filename: undefined });
  }, [setQuery, version, versionId]);

  function selectVersion(id: string) {
    setQuery({ version: id, file: undefined, sha256: undefined, filename: undefined });
  }

  function selectEntry(item: CatalogEntry) {
    if (item.version) selectVersion(item.version.id);
    else if (item.file)
      setQuery({ version: undefined, file: item.file.id, sha256: item.sha256, filename: item.filename });
  }

  const deliveryDetails = version ? (
    <DeliveryDetails key={version.id}
      version={version}
      sourceId={sourceId}
      deviceNames={deviceNames}
      configuredPeers={catalog.data?.configured_peer_ids}
      folderId={folderId}
      provider={provider}
      onFailure={onFailure}
      onRefresh={refreshHistory}
      onOpenVersion={selectVersion}
    />
  ) : (
    <div className="file-delivery">
      <h3>Доставка этой версии</h3>
      <p>Нет наблюдений по получателям.</p>
    </div>
  );

  return (
    <div className="file-browser">
      <div className="file-location">
        <PageLink to={folder ? folderPath(folder) : "/folders"}>
          <Icon name="folder" /> {folder ? folderName(folder, preferences) : "К папкам"}
        </PageLink>
      </div>
      <ResourceNotice resource={catalog} onRetry={refresh} />
      {catalog.data && scope && !catalog.error && (
        <section className="file-scope" aria-labelledby="file-scope-title">
          <h2 id="file-scope-title">{catalog.data.topology.label}</h2>
          <dl>
            <div><dt>Источник</dt><dd>{source || "Устройство не определено"}</dd></div>
            <div><dt>Хранение</dt><dd>Копия на VPS</dd></div>
          </dl>
          <h3>Участники обмена</h3>
          {!!(scope.peers.length || scope.missing.length) ? (
            <ul>
              {scope.peers.map((peer, index) => (
                <li key={peer.node_id ?? `peer-${index}`}>
                  <strong>{peer.display_name || peer.device_id || "Неизвестное устройство"}</strong>
                  {" · "}
                  {scope.direct.has(peer.device_id ?? "") ? "Прямой обмен" : "Связь через другие копии"}
                  {(peer.relationship !== "confirmed" || peer.is_stale) && " · Связь требует проверки"}
                  {peer.display_name && peer.device_id && <small>{peer.device_id}</small>}
                </li>
              ))}
              {scope.missing.map((id) => <li key={id}>{id} · Связь требует проверки</li>)}
            </ul>
          ) : <p>Другие устройства в составе обмена не обнаружены.</p>}
          <p>Обязательные получатели назначаются отдельно для каждой версии в деталях доставки.</p>
          {scope.key ? (
            <label className="file-consent">
              <input type="checkbox" checked={approved === scope.key} disabled={!canConfirm}
                onChange={(event) => setApproved(event.target.checked ? scope.key : null)} />
              Подтверждаю показанный состав обмена
            </label>
          ) : (
            <p className="notice" role="status">Загрузка заблокирована. Состав обмена не подтверждён.</p>
          )}
        </section>
      )}
      <UploadQueue
        provider={provider}
        folderId={folderId}
        available={!!catalog.data && !catalog.error}
        confirmedScope={canConfirm && approved === scope?.key ? approved : null}
        onFailure={onFailure}
        onChange={refresh}
      />
      {(catalog.data || history.data) && (
        <div className="file-grid">
          <section className="file-list">
            <h2>Файлы на VPS <span>{items.length}</span></h2>
            <div className="file-list-actions">
              <button type="button" className="text-link" aria-pressed={showArchive}
                onClick={() => setQuery({ archive: showArchive ? undefined : "1" })}>
                Архивные версии
              </button>
            </div>
            <label className="file-search">
              Поиск по имени
              <input type="search" value={search} onChange={(event) => setQuery({ search: event.target.value })} />
            </label>
            {!visible.length && <p>{nameQuery ? "По этому запросу файлов нет." : "В этой копии пока нет файлов."}</p>}
            {visible.map((item) => (
              <button className="file-row" key={item.key} aria-pressed={entry === item}
                onClick={() => selectEntry(item)}>
                <Icon name={item.file?.type.startsWith("image/") ? "photo" : "docs"} />
                <span>
                  {item.name}
                  <small>{sizeLabel(item.size)} · {date.format(new Date(item.timestamp))}</small>
                  <small>SHA-256 · {item.sha256.slice(0, 12)}</small>
                  {item.version?.source === "local" && <small>С устройства</small>}
                  {item.version?.ended_at && <small>Архивная версия</small>}
                </span>
                <Icon name="arrow" />
              </button>
            ))}
            {history.data?.more && (
              <div className="file-list-actions">
                <button type="button" className="text-link" disabled={history.loading}
                  onClick={() => setPages((count) => count + 1)}>
                  Загрузить ещё версии
                </button>
              </div>
            )}
            {history.error && <ResourceNotice resource={history} onRetry={refreshHistory} />}
          </section>
          {file ? (
            <FileCopy
              key={file.id + file.sha256}
              file={file}
              readPart={readPart}
              onFailure={onFailure}
              syncStatus={deliveryDetails}
            />
          ) : entry ? (
            <section className="file-copy">
              <h2>{entry.name}</h2>
              <p>{version?.ended_at
                ? "Содержимое архивной версии недоступно."
                : "Шлюз не предоставил файл для просмотра и скачивания."}</p>
              <details>
                <summary>Имя на диске и SHA-256</summary>
                <code>{entry.filename}</code><code>{entry.sha256}</code>
              </details>
              {deliveryDetails}
            </section>
          ) : (
            <div className="file-empty">
              <Icon name="docs" />
              <h2>{selected || versionId ? "Эта версия недоступна" : "Просмотр файла"}</h2>
              <p>{versionId && history.data?.more
                ? "Загрузите ещё записи истории, чтобы найти эту версию."
                : selected || versionId
                ? "Выберите доступную версию в списке, чтобы открыть её явно."
                : "Выберите файл, чтобы открыть его версию на VPS."}</p>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
