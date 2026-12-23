import { useEffect, useRef, useState } from "react";
import { isProviderError, type ApiProvider, type StoredFile } from "../provider";
import type { OnFailure } from "../ui";
import { recipients } from "./recipients";
import { ACCEPT, CHUNK, MAX_SIZE, digest, encode, sizeLabel } from "./transfer";

type Job = {
  id: string;
  file: File;
  state: "queued" | "running" | "interrupted" | "saved" | "cancelled";
  offset: number;
  message?: string;
};

const stateLabels = {
  queued: "В очереди",
  running: "Передаём на VPS",
  interrupted: "Передача остановлена",
  saved: "Записано на VPS",
  cancelled: "Отменено",
};

function missingUpload(error: unknown) {
  return isProviderError(error) && error.code === "upload_missing";
}

function verifySaved(saved: StoredFile, job: Job, sha256: string) {
  if (saved.id !== job.id || saved.sha256 !== sha256 || saved.size !== job.file.size)
    throw new Error("Сервер не подтвердил запись выбранной версии.");
}

export function UploadQueue({
  provider,
  folderId,
  available,
  confirmedScope,
  onFailure,
  onChange,
}: {
  provider: ApiProvider;
  folderId: string;
  available: boolean;
  confirmedScope: string | null;
  onFailure: OnFailure;
  onChange: () => void;
}) {
  const [jobs, setJobs] = useState<Job[]>([]);
  const [busy, setBusy] = useState(false);
  const [cancelling, setCancelling] = useState<string>();
  const [error, setError] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const active = useRef<string | null>(null);
  const cancelled = useRef(new Set<string>());
  const lifetime = useRef<AbortController>(null);
  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    return () => controller.abort();
  }, []);

  function update(id: string, patch: Partial<Job>) {
    setJobs((items) => items.map((job) => job.id === id ? { ...job, ...patch } : job));
  }

  function add(files: FileList | null) {
    if (!files || !confirmedScope || busy) return;
    const added: Job[] = [];
    const rejected: string[] = [];
    for (const file of files) {
      if (!file.size || file.size > MAX_SIZE ||
          !ACCEPT.split(",").some((ext) => file.name.toLowerCase().endsWith(ext))) {
        rejected.push(file.name);
      } else {
        const id = crypto.randomUUID().replaceAll("-", "").slice(0, 16);
        added.push({ id, file, state: "queued", offset: 0 });
      }
    }
    setError(rejected.length ? "Проверьте тип и размер файлов: " + rejected.join(", ") : "");
    setJobs((old) => [...old, ...added]);
  }

  async function checkScope(signal: AbortSignal) {
    const catalog = await provider.gatewayCatalog(folderId, signal);
    if (recipients(catalog).key !== confirmedScope)
      throw new Error("Состав обмена изменился или его нельзя проверить. Проверьте получателей.");
  }

  async function cancelOnServer(job: Job, signal: AbortSignal) {
    try {
      await provider.gatewayCancelUpload(folderId, job.id, signal);
      return "cancelled";
    } catch (reason) {
      if (missingUpload(reason)) return "cancelled";
      if (!isProviderError(reason) || reason.code !== "upload_conflict") throw reason;
      const { saved } = await provider.gatewayUploadStatus(folderId, job.id, signal);
      if (!saved) throw reason;
      verifySaved(saved, job, await digest(await job.file.arrayBuffer()));
      return "saved";
    }
  }

  async function transmit(job: Job, signal: AbortSignal): Promise<Job["state"]> {
    const { file, id } = job;
    const bytes = await file.arrayBuffer();
    const sha256 = await digest(bytes);
    let offset = 0;
    if (job.state === "interrupted") {
      const progress = await provider.gatewayUploadStatus(folderId, id, signal).catch((reason) => {
        if (missingUpload(reason)) return { next_offset: 0, saved: null };
        throw reason;
      });
      if (progress.saved) {
        verifySaved(progress.saved, job, sha256);
        return "saved";
      }
      offset = progress.next_offset;
      if (offset === file.size) offset = Math.floor((file.size - 1) / CHUNK) * CHUNK;
      if (!Number.isInteger(offset) || offset < 0 || offset >= file.size || offset % CHUNK)
        throw new Error("Сервер вернул недопустимую позицию загрузки.");
      update(id, { offset });
    }
    await checkScope(signal);
    for (let position = offset; position < file.size; position += CHUNK) {
      const length = Math.min(file.size - position, CHUNK);
      const end = position + length;
      if (position !== offset && end === file.size) await checkScope(signal);
      if (cancelled.current.has(id)) return cancelOnServer(job, signal);
      const part = await provider.gatewayUploadPart(folderId, {
        id, name: file.name, size: file.size, offset: position, sha256,
        data: encode(new Uint8Array(bytes, position, length)),
      }, signal);
      if (part.next_offset !== end || (end === file.size) !== !!part.saved)
        throw new Error("Не удалось подтвердить позицию или публикацию файла.");
      update(id, { offset: end });
      if (part.saved) {
        verifySaved(part.saved, job, sha256);
        return "saved";
      }
    }
    throw new Error("Сервер не подтвердил запись файла.");
  }

  async function run(retry?: Job) {
    const signal = lifetime.current?.signal;
    if (busy || active.current || !signal || !confirmedScope) return;
    const pending = jobs.filter((job) => job.state === "queued");
    const batch = retry ? [retry, ...pending] : pending;
    setBusy(true);
    try {
      for (const job of batch) {
        if (signal.aborted) break;
        if (cancelled.current.has(job.id)) continue;
        active.current = job.id;
        update(job.id, { state: "running", message: undefined });
        try {
          let state: Job["state"];
          try {
            state = await transmit(job, signal);
          } catch (reason) {
            if (!cancelled.current.has(job.id) || signal.aborted) throw reason;
            state = await cancelOnServer(job, signal);
          }
          if (!signal.aborted) update(job.id, { state });
        } catch (reason) {
          if (!signal.aborted) {
            onFailure(reason);
            update(job.id, {
              state: "interrupted",
              message: reason instanceof Error ? reason.message : "Не удалось загрузить файл.",
            });
          }
          break;
        } finally {
          cancelled.current.delete(job.id);
          active.current = null;
        }
      }
    } finally {
      cancelled.current.clear();
      if (!signal.aborted) {
        setBusy(false);
        setCancelling(undefined);
        onChange();
      }
    }
  }

  async function cancel(job: Job) {
    if (job.state === "queued") {
      if (busy) cancelled.current.add(job.id);
      update(job.id, { state: "cancelled" });
      return;
    }
    if (active.current === job.id) {
      cancelled.current.add(job.id);
      setCancelling(job.id);
      return;
    }
    const signal = lifetime.current?.signal;
    if (busy || active.current || !signal) return;
    active.current = job.id;
    setBusy(true);
    setCancelling(job.id);
    try {
      const state = await cancelOnServer(job, signal);
      if (!signal.aborted) update(job.id, { state, message: undefined });
    } catch (reason) {
      if (!signal.aborted) {
        onFailure(reason);
        update(job.id, { message: reason instanceof Error ? reason.message : "Не удалось отменить загрузку." });
      }
    } finally {
      active.current = null;
      if (!signal.aborted) {
        setBusy(false);
        setCancelling(undefined);
        onChange();
      }
    }
  }

  const interrupted = jobs.some((job) => job.state === "interrupted");
  if (!available && !jobs.length) return null;
  return (
    <section className="file-queue" aria-label="Очередь загрузки">
      <div className="file-drop" onDragOver={(event) => event.preventDefault()} onDrop={(event) => {
        event.preventDefault();
        add(event.dataTransfer.files);
      }}>
        <div className="file-intro">
          <h2>Загрузка в эту копию</h2>
          <p>JPEG, PNG, WebP, HEIC, PDF или TXT · до 15 МБ</p>
        </div>
        <input ref={input} hidden type="file" accept={ACCEPT} multiple aria-label="Файлы для загрузки"
          disabled={!confirmedScope || busy} onChange={(event) => {
            add(event.target.files);
            event.target.value = "";
          }} />
        <button className="btn" disabled={!confirmedScope || busy} onClick={() => input.current?.click()}>
          Выбрать файлы
        </button>
      </div>
      {error && <p className="notice notice-error" role="alert">{error}</p>}
      {!!jobs.length && (
        <ul className="file-queue-list">
          {jobs.map((job) => (
            <li key={job.id}>
              <div>
                <strong>{job.file.name}</strong>
                <p>{cancelling === job.id ? "Проверяем отмену…" : stateLabels[job.state]} · {sizeLabel(job.file.size)}</p>
                {job.state === "running" && (
                  <progress aria-label={"Передано на VPS: " + job.file.name} max={job.file.size} value={job.offset} />
                )}
                {job.message && <p role="alert">{job.message}</p>}
              </div>
              <div className="file-queue-actions">
                {job.state === "interrupted" && (
                  <button className="btn" onClick={() => void run(job)} disabled={busy || !confirmedScope}>
                    Продолжить
                  </button>
                )}
                {["queued", "running", "interrupted"].includes(job.state) && (
                  <button className="btn" onClick={() => void cancel(job)} disabled={cancelling === job.id}>
                    Отменить
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
      {jobs.some((job) => job.state === "queued") && (
        <button className="btn primary" disabled={!confirmedScope || busy || interrupted} onClick={() => void run()}>
          Загрузить очередь
        </button>
      )}
    </section>
  );
}
