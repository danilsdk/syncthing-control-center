import { useCallback, useRef, useState } from "react";
import { hasLocalSetup } from "./setup/SetupNextStep";
import { LocalDevices } from "./devices/LocalDevices";
import { AgentSetup } from "./agents/AgentSetup";
import { ApiProvider } from "./provider";
import type { WorkspaceData } from "./folders";
import { Icon } from "./icons";
import { folderPath } from "./identity";
import { PageLink } from "./navigation";
import type { Connection, Folder, Node, NodeChange } from "./types";
import { Badge, formatTime, ResourceNotice, useResource } from "./ui";
import "./devices.css";

type Props = WorkspaceData & { foldersReady: boolean };
const access = (allowed?: boolean) =>
  allowed ? "Управление и наблюдение" : "Только наблюдение";

function Folders({ items }: { items: Folder[] }) {
  const present = items.filter((f) => f.present);
  if (!present.length) return <p>На устройстве пока нет папок Syncthing.</p>;
  return (
    <ul className="device-folders">
      {present.map((f) => (
        <li key={f.id}>
          <PageLink to={folderPath(f)}>
            <Icon name="folder" />
            <span>{f.label}</span>
            {f.is_stale ? (
              <small>Данные устарели</small>
            ) : f.actual_paused === true ? (
              <small>На паузе</small>
            ) : null}
            <Icon name="arrow" />
          </PageLink>
        </li>
      ))}
    </ul>
  );
}

function Registration({
  source,
  onBack,
  onDone,
  provider,
  onRefresh,
  onFailure,
}: Props & {
  source: Connection;
  onBack: () => void;
  onDone: () => void;
}) {
  const [name, setName] = useState(source.display_name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [node, setNode] = useState<Node>();
  const [found, setFound] = useState<Folder[]>();
  const pending = useRef(false);
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (pending.current || !name.trim()) return;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      // A retry after a failed folder read must never repeat registration.
      const current =
        node ??
        (await provider.registerNode(source.connection_ref, name.trim()));
      if (
        !current.id ||
        !current.enabled ||
        current.api_status !== "ok" ||
        current.is_stale ||
        !current.syncthing_device_id
      ) {
        onRefresh();
        throw new Error(
          "Сервер не подтвердил идентичность. Обновите список устройств.",
        );
      }
      setNode(current);
      onRefresh();
      const items = await provider.listFolders(current.id);
      if (items.some((f) => f.node_id !== current.id))
        throw new Error(
          "Ответ содержит папки другого узла. Повторите проверку.",
        );
      setFound(items);
    } catch (e) {
      onFailure(e);
      setError(
        e instanceof Error ? e.message : "Не удалось проверить подключение.",
      );
    } finally {
      setBusy(false);
      pending.current = false;
    }
  }
  return (
    <form className="device-form" onSubmit={submit}>
      {node ? (
        <>
          <div className="device-success" role="status">
            <Icon name="check" /> Идентичность подтверждена
          </div>
          <h2>{node.display_name}</h2>
          <code>{node.syncthing_device_id}</code>
          <p>{access(node.allow_commands)}</p>
          {found && (
            <>
              <h3>Обнаруженные папки</h3>
              <Folders items={found} />
            </>
          )}
        </>
      ) : (
        <>
          <div className="device-step">2 из 2 · {source.connection_ref}</div>
          <h2>Имя устройства</h2>
          <p>
            Это имя увидите только в панели. Сервер сверит Device ID и запросит
            список папок.
          </p>
          <label>
            Название в панели
            <input
              autoFocus
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
              maxLength={80}
              disabled={busy}
              autoComplete="off"
            />
          </label>
          <p className="device-permission">
            <Icon name={source.allow_commands ? "tune" : "eye"} />
            {access(source.allow_commands)}
          </p>
        </>
      )}
      {error && (
        <p className="device-error" role="alert">
          {node && "Устройство добавлено. "}
          {error}
        </p>
      )}
      <div className="device-actions">
        {!found && (
          <button
            className="btn primary"
            disabled={busy || !name.trim()}
            type="submit"
          >
            {busy
              ? node
                ? "Читаем папки…"
                : "Проверяем устройство…"
              : node
                ? "Загрузить папки снова"
                : "Проверить и подключить"}
          </button>
        )}
        <button
          className={found ? "btn primary" : "quiet"}
          type="button"
          disabled={busy}
          onClick={node ? onDone : onBack}
        >
          {node ? "К устройствам" : "Назад"}
        </button>
      </div>
    </form>
  );
}

function Wizard(props: Props & { onDone: () => void }) {
  const { provider, revision, onFailure, onRefresh, onDone } = props;
  const [source, select] = useState<Connection>();
  const sources = useResource(
    useCallback(() => provider.listConnections(), [provider]),
    revision,
    onFailure,
    true,
  );
  if (source)
    return (
      <Registration
        {...props}
        source={source}
        onBack={() => select(undefined)}
      />
    );
  return (
    <div className="device-form">
      <div className="device-step">1 из 2 · Подключение</div>
      <h2>Выберите устройство</h2>
      <p>
        Здесь собраны подключения, подготовленные на сервере. Адрес и ключ
        Syncthing уже настроены.
      </p>
      <ResourceNotice resource={sources} onRetry={onRefresh} />
      {sources.data?.length === 0 && (
        <p>
          Доступных подключений пока нет. Добавьте устройство в настройки
          сервера и обновите список.
        </p>
      )}
      <div className="device-options">
        {sources.data?.map((item) => (
          <button key={item.connection_ref} onClick={() => select(item)}>
            <Icon name="server" />
            <span>
              <strong>{item.display_name}</strong>
              <small>
                {item.connection_ref} · {access(item.allow_commands)}
              </small>
            </span>
            <Icon name="arrow" />
          </button>
        ))}
      </div>
      {!!props.nodes.length && (
        <button className="quiet" onClick={onDone}>
          Отмена
        </button>
      )}
    </div>
  );
}

function DeviceRow({
  node,
  service,
  folders,
  foldersReady,
  onFailure,
  onRefresh,
  provider,
}: Props & { node: Node; service?: React.ReactNode }) {
  const [editing, setEditing] = useState<"name" | "disable" | null>(null);
  const [name, setName] = useState(node.display_name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const status = !node.enabled
    ? "disabled"
    : node.api_status === "ok" && node.is_stale
      ? "stale"
      : node.api_status;
  async function save(change: NodeChange) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await provider.changeNode(node.id, change);
      if (
        result.id !== node.id ||
        ("enabled" in change
          ? result.enabled !== change.enabled
          : result.display_name !== change.display_name)
      )
        throw new Error("Сервер не подтвердил изменение. Обновите список.");
      setEditing(null);
      onRefresh();
    } catch (e) {
      onFailure(e);
      setError(
        e instanceof Error ? e.message : "Не удалось сохранить изменение.",
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <article className="device-row">
      <div className="device-head">
        <div className="device-symbol">
          <Icon name="server" />
        </div>
        <div>
          <h2>{node.display_name}</h2>
          <p>
            {node.enabled
              ? access(node.allow_commands)
              : "Наблюдение выключено"}
          </p>
        </div>
        <Badge value={status} />
      </div>
      {service}
      {status === "identity_mismatch" && (
        <p className="device-error">
          Device ID изменился. Команды заблокированы. Проверьте устройство и
          подготовьте новое подключение для другой идентичности.
        </p>
      )}
      <dl>
        <div>
          <dt>Последняя проверка</dt>
          <dd>{formatTime(node.last_checked_at, "medium")}</dd>
        </div>
        <div>
          <dt>Последняя успешная связь</dt>
          <dd>{formatTime(node.last_seen_at, "medium")}</dd>
        </div>
      </dl>
      <details>
        <summary>Device ID</summary>
        <code>{node.syncthing_device_id ?? "Нет данных"}</code>
      </details>
      {node.enabled &&
        (foldersReady || folders.some((f) => f.node_id === node.id)) && (
          <Folders items={folders.filter((f) => f.node_id === node.id)} />
        )}
      {!editing ? (
        <div className="device-actions">
          <button
            disabled={busy}
            className="btn"
            onClick={() => {
              setName(node.display_name);
              setEditing("name");
              setError("");
            }}
          >
            <Icon name="edit" />
            Переименовать
          </button>
          {node.enabled ? (
            <button
              className="quiet"
              onClick={() => {
                setEditing("disable");
                setError("");
              }}
            >
              Отключить
            </button>
          ) : (
            <button
              disabled={busy}
              className="btn"
              onClick={() => void save({ enabled: true })}
            >
              Включить наблюдение
            </button>
          )}
        </div>
      ) : (
        <form
          className="device-edit"
          onSubmit={(e) => {
            e.preventDefault();
            void save(
              editing === "name"
                ? { display_name: name.trim() }
                : { enabled: false },
            );
          }}
        >
          {editing === "name" ? (
            <label>
              Новое имя
              <input
                autoFocus
                maxLength={80}
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                disabled={busy}
              />
            </label>
          ) : (
            <>
              <h3>Отключить устройство?</h3>
              <p>
                Панель перестанет опрашивать узел и отправлять новые команды по
                расписанию. Уже отправленная команда может завершиться. Файлы,
                настройки Syncthing и история сохранятся.
              </p>
            </>
          )}
          <div className="device-actions">
            <button
              type="submit"
              className="btn"
              disabled={busy || (editing === "name" && !name.trim())}
            >
              {editing === "name" ? "Сохранить" : "Подтвердить отключение"}
            </button>
            <button
              type="button"
              className="quiet"
              disabled={busy}
              onClick={() => {
                setEditing(null);
                setError("");
              }}
            >
              Отмена
            </button>
          </div>
        </form>
      )}
      {error && (
        <p role="alert" className="device-error">
          {error}
        </p>
      )}
    </article>
  );
}

export function Devices(props: Props) {
  if (props.provider instanceof ApiProvider && (props.provider.desktop ? props.provider.hasLocalSetup() : hasLocalSetup())) {
    return (
      <LocalDevices
        {...props}
        provider={props.provider}
        renderNode={(node, service) => (
          <DeviceRow key={node.id} {...props} node={node} service={service} />
        )}
      />
    );
  }
  return <DirectDevices {...props} />;
}

function DirectDevices(props: Props) {
  const { nodes, folders, foldersReady, provider, revision, onFailure } = props;
  const [adding, setAdding] = useState(!nodes.length);
  const [showAgents, setShowAgents] = useState(false);
  const peers = useResource(
    useCallback(
      (signal: AbortSignal) =>
        foldersReady
          ? provider.listPeerIds(
              folders.filter((f) => f.present && !f.is_stale),
              signal,
            )
          : Promise.resolve([]),
      [provider, folders, foldersReady],
    ),
    revision,
    onFailure,
  );
  const nearby = (peers.data ?? []).filter(
    (id) => !nodes.some((node) => node.syncthing_device_id === id),
  );
  const wizard = adding || !nodes.length;
  return (
    <div className="device-layout">
      <section className="device-list">
        {provider instanceof ApiProvider && (
          <>
            <button type="button" className="btn" aria-expanded={showAgents} onClick={() => setShowAgents(!showAgents)}>
              Локальные службы
            </button>
            {showAgents && <AgentSetup provider={provider} onFailure={onFailure} />}
          </>
        )}
        <div className="device-toolbar">
          <h2>
            {!nodes.length
              ? "Первое подключение"
              : wizard
                ? "Подключение устройства"
                : "Устройства в панели"}
          </h2>
          {!wizard && (
            <button className="btn primary" onClick={() => setAdding(true)}>
              <Icon name="add" />
              Подключить устройство
            </button>
          )}
        </div>
        {!nodes.length && (
          <p>
            Подключите экземпляр Syncthing, чтобы увидеть его папки и состояние
            связи.
          </p>
        )}
        {wizard && (
          <aside className="device-wizard">
            <Wizard {...props} onDone={() => setAdding(false)} />
          </aside>
        )}
        {!wizard &&
          nodes.map((node) => (
            <DeviceRow {...props} key={node.id} node={node} />
          ))}
        {!wizard && nearby.length > 0 && (
          <section className="device-row">
            <h2>Видны через соседей</h2>
            <p>
              Эти устройства указаны в папках других узлов. Прямой связи с
              панелью нет, команды недоступны.
            </p>
            {nearby.map((id) => (
              <code key={id}>{id}</code>
            ))}
          </section>
        )}
        {peers.error && (
          <p>Не удалось проверить связи с соседними устройствами.</p>
        )}
      </section>
      <aside className="device-note">
        <h2>Права подключения</h2>
        <div>
          <Icon name="tune" />
          <div>
            <h3>Управление и наблюдение</h3>
            <p>Панель может менять паузу папок по расписанию.</p>
          </div>
        </div>
        <div>
          <Icon name="eye" />
          <div>
            <h3>Только наблюдение</h3>
            <p>Видны папки и состояние связи. Команды отключены на сервере.</p>
          </div>
        </div>
      </aside>
    </div>
  );
}
