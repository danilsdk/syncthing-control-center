import { useCallback, useEffect, useState } from "react";
import { DeliveryAlerts } from "../alerts/DeliveryAlerts";
import { NotificationForm } from "../alerts/NotificationForm";
import { Brand } from "../chrome";
import { FileCopy } from "../files";
import { PageLink, useRoute } from "../navigation";
import type { ApiProvider, StoredFile } from "../provider";
import type { ScopedFolder } from "../types";
import {
  ErrorNotice,
  formatTime,
  ResourceNotice,
  StateCard,
  useResource,
  type OnFailure,
} from "../ui";

export function OperatorWorkspace({
  provider,
  user,
  onFailure,
  onLogout,
}: {
  provider: ApiProvider;
  user: string;
  onFailure: OnFailure;
  onLogout: () => void;
}) {
  const route = useRoute();
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState("");
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  const load = useCallback(
    (signal: AbortSignal) => provider.listAccessibleFolders(signal),
    [provider],
  );
  const folders = useResource(load, revision, onFailure, true);

  useEffect(() => {
    const visible = () => { if (!document.hidden) refresh(); };
    const timer = setInterval(visible, provider.localCenter ? 5_000 : 30_000);
    document.addEventListener("visibilitychange", visible);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [refresh, provider]);

  async function logout() {
    try {
      await provider.logout();
      onLogout();
    } catch (reason) {
      onFailure(reason);
      setError(reason instanceof Error ? reason.message : "Не удалось выйти.");
    }
  }

  const list =
    (route.section === "overview" || route.section === "folders") && !route.id;
  function alerts(item: ScopedFolder) {
    return (
      item.permissions.view_status && (
        <DeliveryAlerts
          scoped
          key={item.id}
          folder={item}
          provider={provider}
          revision={revision}
          onFailure={onFailure}
          onRefresh={refresh}
        />
      )
    );
  }
  const folder =
    !route.sub && folders.data?.find((item) => item.id === route.id);
  const detail = route.section === "folders" && folder;
  const files =
    route.section === "files" && folder && folder.permissions.read_files;
  return (
    <div className="scc objects">
      <header className="mast">
        <Brand />
        <nav aria-label="Разделы">
          <PageLink
            to="/overview"
            aria-current={route.section === "overview" ? "page" : undefined}
          >
            Обзор
          </PageLink>
          <PageLink
            to="/folders"
            aria-current={route.section === "folders" ? "page" : undefined}
          >
            Папки
          </PageLink>
        </nav>
        <div className="operator">
          <span>{user}</span>
          <button type="button" className="btn" onClick={() => void logout()}>
            Выйти
          </button>
        </div>
      </header>
      <main className="page-a">
        <header className="title-a">
          <h1>
            {detail || files
              ? folder.label
              : list
                ? "Доступные папки"
                : "Раздел недоступен"}
          </h1>
          <button type="button" className="btn" onClick={refresh}>
            Обновить
          </button>
        </header>
        {error && <ErrorNotice message={error} />}
        <ResourceNotice resource={folders} onRetry={refresh} />
        {list && folders.data && (
          <section className="panel alert-panel">
            {folders.data.length ? (
              <ul className="alert-items">
                {folders.data.map((item) => (
                  <li key={item.id}>
                    <PageLink className="text-link" to={`/folders/${item.id}`}>
                      {item.label}
                    </PageLink>
                    <Observation folder={item} />
                    {route.section === "overview" && alerts(item)}
                  </li>
                ))}
              </ul>
            ) : (
              <p>Папок с выданным доступом пока нет.</p>
            )}
          </section>
        )}
        {detail && (
          <>
            <section className="panel alert-panel">
              <h2>Состояние копии</h2>
              <Observation folder={folder} />
              {alerts(folder)}
              {folder.permissions.read_files && (
                <PageLink className="text-link" to={`/files/${folder.id}`}>
                  Открыть файлы →
                </PageLink>
              )}
            </section>
            {folder.permissions.view_status && (
              <NotificationForm
                key={folder.id}
                folderId={folder.id}
                provider={provider}
                onFailure={onFailure}
              />
            )}
          </>
        )}
        {files && (
          <OperatorFiles
            key={folder.id}
            folder={folder}
            provider={provider}
            revision={revision}
            onFailure={onFailure}
            onRefresh={refresh}
          />
        )}
        {!list && !detail && !files && !folders.loading && (
          <StateCard title="Нет доступа к этому разделу">
            <PageLink to="/overview">К доступным папкам</PageLink>
          </StateCard>
        )}
      </main>
    </div>
  );
}

function Observation({ folder }: { folder: ScopedFolder }) {
  if (!folder.permissions.view_status)
    return <p>Доступ к состоянию не выдан.</p>;
  if (folder.present === false) return <p>Копия отсутствует.</p>;
  if (folder.actual_paused === null || !folder.config_observed_at)
    return <p>Состояние не определено.</p>;
  return (
    <p>
      Последнее наблюдение · {folder.actual_paused ? "на паузе" : "пауза снята"}{" "}
      · {formatTime(folder.config_observed_at)} UTC
    </p>
  );
}

function OperatorFiles({
  folder,
  provider,
  revision,
  onFailure,
  onRefresh,
}: {
  folder: ScopedFolder;
  provider: ApiProvider;
  revision: number;
  onFailure: OnFailure;
  onRefresh: () => void;
}) {
  const [selected, setSelected] = useState<StoredFile>();
  const load = useCallback(
    (signal: AbortSignal) => provider.gatewayCatalog(folder.id, signal),
    [folder.id, provider],
  );
  const catalog = useResource(load, revision, onFailure);
  const readPart = useCallback(
    (id: string, offset: number, sha256: string, signal: AbortSignal) =>
      provider.gatewayFilePart(folder.id, id, offset, sha256, signal),
    [folder.id, provider],
  );
  const items = catalog.data?.items;
  const file = items?.find(
    (item) => item.id === selected?.id && item.sha256 === selected.sha256,
  );
  return (
    <section className="panel alert-panel">
      <PageLink className="text-link" to={`/folders/${folder.id}`}>
        К состоянию копии
      </PageLink>
      <ResourceNotice resource={catalog} onRetry={onRefresh} />
      {items && (
        <div className="file-grid">
          <section className="file-list">
            <h2>Файлы на VPS</h2>
            {!items.length && <p>В копии пока нет файлов.</p>}
            {items.map((item) => (
              <button
                type="button"
                className="file-row"
                key={item.id}
                aria-pressed={file === item}
                onClick={() => setSelected(item)}
              >
                {item.name}
              </button>
            ))}
          </section>
          {file && (
            <FileCopy
              key={file.id + file.sha256}
              file={file}
              readPart={readPart}
              onFailure={onFailure}
              syncStatus={null}
            />
          )}
        </div>
      )}
    </section>
  );
}
