import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import type { WorkspaceData } from "./folders";
import { folderName, folderPath, useSettings } from "./identity";
import { Icon } from "./icons";
import { PageLink } from "./navigation";
import type { ApiProvider, StoredFile, SyncStatus } from "./provider";
import { ResourceNotice, useResource, type OnFailure } from "./ui";
import { ACCEPT, CHUNK, MAX_SIZE, date, digest, encode, sizeLabel } from "./files/transfer";
import "./files.css";

const labels = {
  waiting: "Ожидаем копию",
  available: "Копия по данным Syncthing",
  paused: "На паузе",
  unknown: "Нет данных",
  offline: "Нет связи",
};

function Delivery({
  provider,
  id,
  sha256,
  revision,
  onFailure,
}: {
  provider: ApiProvider;
  id: string;
  sha256: string;
  revision: number;
  onFailure: OnFailure;
}) {
  const [status, setStatus] = useState<SyncStatus>();
  useEffect(() => {
    let current = true;
    let timer: ReturnType<typeof setTimeout>;
    async function check() {
      let next: SyncStatus | undefined;
      try {
        next = await provider.fileStatus(id, sha256);
      } catch (e) {
        if (current) onFailure(e);
      }
      if (!current) return;
      setStatus(next ?? { paused: null, indexed: null, peers: [] });
      timer = setTimeout(
        check,
        next?.paused === false && next.peers.some((p) => p.state === "waiting")
          ? 5000
          : 20000,
      );
    }
    void check();
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [provider, id, sha256, revision, onFailure]);
  return (
    <div className="file-delivery" aria-live="polite">
      <h3>Синхронизация</h3>
      <p>
        {!status
          ? "Проверяем устройства…"
          : status.paused === null
            ? "Нет свежих данных Syncthing."
            : status.paused
              ? "Передача на паузе. Файл останется на сервере до возобновления."
              : status.indexed === null
                ? "Не удалось сверить содержимое с индексом Syncthing. Доставка не подтверждена."
                : !status.indexed
                  ? "Syncthing ещё не подтвердил версию файла."
                  : status.peers.some((peer) => peer.state === "available")
                    ? "Для независимой проверки сравните SHA-256 файла из подпапки Uploads на устройстве с хешем ниже."
                    : "Файл в индексе Syncthing. Ждём подтверждения от устройств."}
      </p>
      {status?.peers.map((peer, i) => (
        <div className="file-peer" key={i}>
          <span>{peer.name}</span>
          <span className={"file-state " + peer.state}>
            {labels[peer.state]}
          </span>
        </div>
      ))}
      {status?.paused === false &&
        status.peers.some((peer) => peer.state === "offline") && (
          <p>
            Если нет связи, откройте приложение синхронизации на устройстве.
          </p>
        )}
    </div>
  );
}

export function FileCopy({
  file,
  readPart,
  syncStatus,
  diskPrefix = "",
  original,
  onFailure,
}: {
  file: StoredFile;
  readPart: (id: string, offset: number, sha256: string, signal: AbortSignal) =>
    Promise<{ data: string }>;
  syncStatus?: ReactNode;
  diskPrefix?: string;
  original?: string;
  onFailure: OnFailure;
}) {
  const [copy, setCopy] = useState<{
    url: string;
    hash: string;
    text?: string;
  }>();
  const [error, setError] = useState("");
  const [broken, setBroken] = useState(false);
  const [retry, setRetry] = useState(0);
  const summary = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (original && window.matchMedia("(max-width: 760px)").matches)
      summary.current?.scrollIntoView({ block: "start" });
  }, [original]);
  const image = ["image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"].includes(file.type);
  useEffect(() => {
    let current = true;
    let url = "";
    const controller = new AbortController();
    async function read() {
      if (!Number.isInteger(file.size) || file.size <= 0 || file.size > MAX_SIZE)
        throw new Error("Сервер вернул недопустимый размер файла.");
      const bytes = new Uint8Array(file.size);
      for (let offset = 0; offset < file.size; offset += CHUNK) {
        const part = await readPart(file.id, offset, file.sha256, controller.signal);
        if (!current) return;
        const data = atob(part.data);
        if (data.length !== Math.min(file.size - offset, CHUNK))
          throw new Error("Сервер вернул неполную копию.");
        for (let i = 0; i < data.length; i++)
          bytes[offset + i] = data.charCodeAt(i);
      }
      const hash = await digest(bytes.buffer);
      if (hash !== file.sha256)
        throw new Error("Содержимое изменилось. Обновите список файлов.");
      if (original && hash !== original)
        throw new Error("Копия на сервере отличается от выбранного файла.");
      if (!current) return;
      const text =
        file.type === "text/plain"
          ? new TextDecoder().decode(bytes.subarray(0, 2048))
          : undefined;
      url = URL.createObjectURL(
        new Blob([bytes], {
          type: image ? file.type : "application/octet-stream",
        }),
      );
      setCopy({ url, hash, text });
    }
    setCopy(undefined);
    setError("");
    read().catch((e) => {
      if (!current) return;
      onFailure(e);
      setError(e instanceof Error ? e.message : "Не удалось прочитать файл.");
    });
    return () => {
      current = false;
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [
    file.id,
    file.size,
    file.type,
    file.sha256,
    original,
    image,
    readPart,
    retry,
    onFailure,
  ]);
  return (
    <section className="file-copy">
      <div ref={summary} className="file-summary">
        <h2>{file.name}</h2>
        {copy && (
          <a className="btn" href={copy.url} download={file.name}>
            Скачать
          </a>
        )}
      </div>
      {copy && (
        <p className="file-confirm" role="status">
          <Icon name="check" />
          {original
            ? "Копия на сервере совпадает с оригиналом"
            : "Файл прочитан с сервера"}
        </p>
      )}
      {syncStatus}
      {error ? (
        <div role="alert">
          {error}{" "}
          <button className="text-link" onClick={() => setRetry(retry + 1)}>
            Повторить
          </button>
        </div>
      ) : !copy ? (
        <p role="status">Читаем копию с сервера…</p>
      ) : (
        <>
          <div className="file-preview">
            {image && !broken ? (
              <img
                alt={file.name}
                src={copy.url}
                onError={() => setBroken(true)}
              />
            ) : copy.text !== undefined ? (
              <pre>{copy.text}</pre>
            ) : (
              <p>Скачайте файл для просмотра на устройстве.</p>
            )}
          </div>
          <details>
            <summary>Имя на диске и SHA-256</summary>
            <code>{diskPrefix}{file.filename}</code>
            <code>{copy.hash}</code>
          </details>
        </>
      )}
    </section>
  );
}

export function Files({
  provider,
  revision,
  onFailure,
  folders,
  rules,
}: WorkspaceData & {
  provider: ApiProvider;
}) {
  const input = useRef<HTMLInputElement>(null);
  const busy = useRef(false);
  const [progress, setProgress] = useState<number>();
  const [error, setError] = useState("");
  const [drag, setDrag] = useState(false);
  const [reload, setReload] = useState(0);
  const [selected, setSelected] = useState("");
  const [uploaded, setUploaded] = useState<{ id: string; hash: string }>();
  const load = useCallback(() => provider.listFiles(), [provider]);
  const readPart = useCallback(
    (id: string, offset: number, sha256: string, signal: AbortSignal) =>
      provider.filePart(id, offset, sha256, signal),
    [provider],
  );
  const catalog = useResource(load, revision + reload, onFailure, true);
  const prefs = useSettings();
  const folder = folders.find((f) => f.id === catalog.data?.folder_id);
  const rule = rules?.find((r) => r.id === folder?.active_rule_id && r.enabled);
  const items = catalog.data?.items ?? [];
  const file = items.find((f) => f.id === selected) ?? items[0];
  const disabled = progress !== undefined || !catalog.data || !!catalog.error;

  async function upload(f?: File) {
    if (!f || busy.current || disabled) return;
    if (!f.size || f.size > MAX_SIZE)
      return setError("Выберите непустой файл размером до 15 МБ.");
    if (!ACCEPT.split(",").some((ext) => f.name.toLowerCase().endsWith(ext)))
      return setError("Выберите фото, PDF или текстовый файл.");
    setError("");
    busy.current = true;
    setProgress(0);
    try {
      const id = crypto.randomUUID().replaceAll("-", "").slice(0, 16);
      const bytes = await f.arrayBuffer();
      const sha256 = await digest(bytes);
      for (let offset = 0; offset < f.size; offset += CHUNK) {
        const data = encode(
          new Uint8Array(bytes, offset, Math.min(CHUNK, f.size - offset)),
        );
        const { saved } = await provider.uploadPart({
          id,
          name: f.name,
          offset,
          size: f.size,
          sha256,
          data,
        });
        if (offset + CHUNK >= f.size && saved?.id !== id)
          throw new Error(
            "Сервер не подтвердил запись. Проверьте список файлов.",
          );
        setProgress(
          Math.min(100, Math.round((100 * (offset + CHUNK)) / f.size)),
        );
      }
      setUploaded({ id, hash: sha256 });
      setSelected(id);
    } catch (e) {
      onFailure(e);
      setError(e instanceof Error ? e.message : "Не удалось загрузить файл.");
    } finally {
      busy.current = false;
      setProgress(undefined);
      setReload((r) => r + 1);
    }
  }

  return (
    <div className="file-browser">
      <div
        className={"file-drop" + (drag ? " dragging" : "")}
        onDragOver={(e) => {
          e.preventDefault();
          setDrag(true);
        }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDrag(false);
          if (e.dataTransfer.files.length !== 1)
            setError("Перенесите один файл.");
          else void upload(e.dataTransfer.files[0]);
        }}
      >
        <div className="file-intro">
          <h2>Загрузить в общую папку</h2>
          <p>
            Выберите или перетащите файл. Его увидят все участники
            синхронизации.
          </p>
          <p>JPEG, PNG, WebP, HEIC, PDF или TXT · до 15 МБ</p>
        </div>
        <div className="file-actions">
          <input
            ref={input}
            hidden
            type="file"
            accept={ACCEPT}
            aria-label="Загрузить файл"
            onChange={(e) => {
              void upload(e.target.files?.[0]);
              e.target.value = "";
            }}
          />
          <button
            className="btn primary"
            disabled={disabled}
            onClick={() => input.current?.click()}
          >
            <Icon name="add" />
            {progress === undefined
              ? "Выбрать файл"
              : "Загрузка " + progress + "%"}
          </button>
        </div>
      </div>
      {error && (
        <div role="alert" className="notice notice-error">
          {error}
        </div>
      )}
      <ResourceNotice
        resource={catalog}
        onRetry={() => setReload(reload + 1)}
      />
      {catalog.data && !catalog.error && (
        <>
          <div className="file-location">
            {folder && (
              <PageLink to={folderPath(folder)}>
                <Icon name="folder" /> {folderName(folder, prefs)} / Uploads
              </PageLink>
            )}
            {rule && (
              <span>
                <Icon name="clock" />{" "}
                {rule.days_of_week.length === 7 ? "Ежедневно" : "По расписанию"}{" "}
                {rule.start_time}–{rule.end_time} ·{" "}
                {rule.timezone === "Europe/Moscow" ? "МСК" : rule.timezone}
              </span>
            )}
          </div>
          <div className="file-grid">
            <section className="file-list">
              <h2>
                На сервере <span>{items.length}</span>
              </h2>
              {!file && <p>Здесь появятся загруженные файлы.</p>}
              {items.map((item) => (
                <button
                  key={item.id}
                  className="file-row"
                  aria-pressed={file?.id === item.id}
                  onClick={() => setSelected(item.id)}
                >
                  <Icon
                    name={item.type.startsWith("image/") ? "photo" : "docs"}
                  />
                  <span>
                    {item.name}
                    <small>
                      {sizeLabel(item.size)} ·{" "}
                      {date.format(new Date(item.modified))}
                    </small>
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
                diskPrefix="Uploads/"
                original={uploaded?.id === file.id ? uploaded.hash : undefined}
                onFailure={onFailure}
                syncStatus={
                  <Delivery
                    provider={provider}
                    id={file.id}
                    sha256={file.sha256}
                    revision={revision}
                    onFailure={onFailure}
                  />
                }
              />
            ) : (
              <div className="file-empty">
                <Icon name="photo" />
                <h2>Просмотр файла</h2>
                <p>
                  После загрузки вы увидите копию с сервера и статус передачи на
                  устройства.
                </p>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
