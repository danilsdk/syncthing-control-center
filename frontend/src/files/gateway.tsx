import { useCallback, useState } from "react";
import { FileCopy } from "../files";
import type { WorkspaceData } from "../folders";
import { folderName, folderPath, useSettings } from "../identity";
import { Icon } from "../icons";
import { PageLink, useQueryUpdate, useRoute } from "../navigation";
import type { ApiProvider } from "../provider";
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
  const [approved, setApproved] = useState<string | null>(null);
  const refresh = useCallback(() => setReload((count) => count + 1), []);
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
  const preferences = useSettings();
  const { query } = useRoute();
  const setQuery = useQueryUpdate();
  const search = query.get("search") ?? "";
  const nameQuery = search.trim().toLocaleLowerCase("ru");
  const selected = query.get("file");
  const sha256 = query.get("sha256");
  const folder = folders.find((copy) => copy.id === folderId);
  const scope = catalog.data && recipients(catalog.data);
  const node = nodes.find((item) => item.id === catalog.data?.topology.node_id);
  const source = scope?.anchor?.display_name || node?.display_name || scope?.anchor?.device_id;
  const items = catalog.data?.items ?? [];
  const visible = items.filter((item) =>
    [item.name, item.filename].some((name) => name.toLocaleLowerCase("ru").includes(nameQuery)),
  );
  const file = items.find((item) => item.id === selected && item.sha256 === sha256);
  const canConfirm = !!scope?.key && !catalog.loading && !catalog.error;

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
          <p>Получатели для контроля доставки пока не настроены.</p>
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
      {catalog.data && !catalog.error && (
        <div className="file-grid">
          <section className="file-list">
            <h2>Файлы на VPS <span>{items.length}</span></h2>
            <label className="file-search">
              Поиск по имени
              <input type="search" value={search} onChange={(event) => setQuery({ search: event.target.value })} />
            </label>
            {!visible.length && <p>{nameQuery ? "По этому запросу файлов нет." : "В этой копии пока нет файлов."}</p>}
            {visible.map((item) => (
              <button key={item.id + item.sha256} aria-pressed={file === item}
                onClick={() => setQuery({ file: item.id, sha256: item.sha256 })}>
                <Icon name={item.type.startsWith("image/") ? "photo" : "docs"} />
                <span>
                  {item.name}
                  <small>{sizeLabel(item.size)} · {date.format(new Date(item.modified))}</small>
                  <small>SHA-256 · {item.sha256.slice(0, 12)}</small>
                </span>
                <Icon name="arrow" />
              </button>
            ))}
          </section>
          {file ? (
            <FileCopy
              key={file.id + file.sha256}
              file={file}
              readPart={readPart}
              onFailure={onFailure}
              syncStatus={
                <div className="file-delivery">
                  <h3>Доставка этой версии</h3>
                  <p>Нет наблюдений по получателям.</p>
                </div>
              }
            />
          ) : (
            <div className="file-empty">
              <Icon name="docs" />
              <h2>{selected ? "Эта версия недоступна" : "Просмотр файла"}</h2>
              <p>{selected
                ? "Выберите доступную версию в списке, чтобы открыть её явно."
                : "Выберите файл, чтобы открыть его версию на VPS."}</p>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
