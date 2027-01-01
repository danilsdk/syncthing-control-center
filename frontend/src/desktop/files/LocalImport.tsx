import { useEffect, useRef, useState } from "react";
import { sizeLabel } from "../../files/transfer";
import { isProviderError, type ApiProvider } from "../../provider";
import type { DeliveryVersion, DeviceAgent, StorageSettings } from "../../types";
import { available, published, selected, type Available, type Group, type Selection } from "./import";
import { PeerTransfer } from "./PeerTransfer";

type Props = {
  provider: ApiProvider; copy: string; storage: StorageSettings; folderId: string;
  checks: (version: DeliveryVersion) => { safe: boolean };
  agents?: DeviceAgent[]; versions?: DeliveryVersion[]; refresh: () => void; onOpen: (id: string) => void;
};

export function LocalImport(props: Props) {
  const { storage, agents, folderId, copy } = props;
  const members = storage.members.map(m => agents?.find(agent => agent.agent_id === m.agent_id &&
    (agent.status === "online" || agent.status === "offline") &&
    agent.folders.some(folder => folder.folder_id === folderId && folder.allow_files)));
  const source = members.find(member => member?.agent_id === storage.source_agent_id);
  const peer = members.find(member => member && member !== source);
  if (members.length !== 2 || !source || !peer || source.status !== "online" ||
      source.device_id === peer.device_id) return null;
  const key = JSON.stringify([source.agent_id, peer.agent_id, source.device_id, peer.device_id, folderId]);
  const group = { copy, source, peer };
  return <>
    <ImportForm key={"local" + key} {...props} group={group} />
    <PeerTransfer key={"peer" + key} provider={props.provider} group={group} refresh={props.refresh} />
  </>;
}

function failure(error: unknown) {
  const messages: Record<string, string> = {
    file_exists: "Такое имя уже занято. Переименуйте файл перед добавлением. Существующий файл сохранён.",
    selection_changed: "Файл изменился после выбора. Выберите его заново.",
    unsupported_file: "Выберите непустое фото, PDF или TXT до 15 МиБ без ссылок.",
    selection_expired: "Выбор больше не действует. Выберите файл заново.",
    insufficient_space: "В папке недостаточно места для этого файла.",
    import_busy: "Дождитесь завершения предыдущего действия.",
  };
  return isProviderError(error) && Object.hasOwn(messages, error.code) ? messages[error.code] :
    "Добавление недоступно. Проверьте подключение, состав папки и разрешения на этом компьютере.";
}

function ImportForm({ provider, group, versions, refresh, onOpen, checks }: Props & { group: Group }) {
  const { copy, source, peer } = group;
  const [scope, setScope] = useState<Available>();
  const [ticket, setTicket] = useState<Selection>();
  const [agree, setAgree] = useState(false);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef<AbortController | undefined>(undefined);
  const reading = useRef<AbortController | undefined>(undefined);

  async function act(action: "status" | "pick" | "publish" | "cancel") {
    if (pending.current || (action === "publish" && !agree)) return;
    reading.current?.abort();
    const controller = new AbortController();
    const signal = controller.signal;
    pending.current = controller;
    setBusy(true);
    setMessage("");
    setAgree(false);
    setTicket(undefined);
    try {
      if (action === "status") {
        const status = await provider.localImport(copy, { action }, signal);
        if (!available(status, group)) throw new Error();
        setScope(status);
      } else if (action === "pick") {
        const result = await provider.localImport(copy, { action }, signal);
        if ((result as { state?: unknown })?.state === "cancelled") {
          setMessage("Выбор отменён.");
        } else {
          if (!selected(result, group) || result.directory !== scope?.directory) throw new Error();
          setTicket(result);
        }
      } else if (ticket && action === "cancel") {
        await provider.localImport(copy, { action, id: ticket.id }, signal);
        setMessage("Добавление отменено.");
      } else if (ticket && action === "publish") {
        const result = await provider.localImport(copy, { action, id: ticket.id, confirm_write: true }, signal);
        if (!published(result, group, ticket) || !scope) throw new Error();
        setScope({ ...scope, last: result, progress: null });
        refresh();
      }
    } catch (error) {
      if (signal.aborted) return;
      if (action === "publish" && ticket &&
          (!isProviderError(error) || !error.status || error.status >= 500)) {
        // The write may have completed. Only read state after an ambiguous response.
        const status = await provider.localImport(copy, { action: "status" }, signal).catch(() => null);
        if (available(status, group) && published(status.last, group, ticket)) {
          setScope(status);
          refresh();
          return;
        }
        setScope(undefined);
        setMessage("Ответ потерян. Проверьте папку и историю версий. Запись не повторялась.");
      } else {
        if (!isProviderError(error) || ["import_unavailable", "setup_required", "import_denied"].includes(error.code))
          setScope(undefined);
        setMessage(failure(error));
      }
    } finally {
      if (pending.current === controller) {
        pending.current = undefined;
        setBusy(false);
      }
    }
  }

  useEffect(() => {
    void act("status");
    return () => { pending.current?.abort(); pending.current = undefined; };
  }, [provider, copy]);
  useEffect(() => {
    if (!ticket) return;
    const timer = setTimeout(() => {
      setTicket(undefined);
      setAgree(false);
      setMessage("Время выбора истекло. Выберите файл заново.");
    }, ticket.expires_in * 1000);
    return () => clearTimeout(timer);
  }, [ticket]);

  const last = scope?.last;
  const progress = scope?.progress;
  // A receipt can outlive the file. Refresh only the read-only status while the panel is open.
  useEffect(() => {
    if (!last || ticket || busy) return;
    const controller = new AbortController();
    reading.current = controller;
    const timer = setTimeout(async () => {
      const current = await provider.localImport(copy, { action: "status" }, controller.signal)
        .catch(() => undefined);
      if (controller.signal.aborted) return;
      if (available(current, group)) setScope(current);
      else {
        setScope(undefined);
        setMessage("Не удалось обновить сведения о файле. Проверьте доступ к папке.");
      }
    }, progress === null ? 1500 : 10000);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [provider, copy, last, ticket, busy, progress]);
  const version = last && (!progress || progress.observation === "observed") &&
    versions?.find(item => !item.ended_at && item.filename === last.filename &&
      item.size === last.size && item.sha256 === last.sha256 && (!progress || progress.version === item.id));
  const checked = !!version && progress?.independent && checks(version).safe;
  const detail = progress?.local === "changed" ?
    "После добавления файл изменился. Откройте новую версию в истории." :
    progress?.local === "unknown" ? "Сейчас файл в папке не подтверждён." :
    peer.status === "offline" ? "Ждём устройство · " + peer.display_name :
    checked ? "Содержимое совпало на обоих устройствах." :
    progress?.observation === "unavailable" ? "Сверка недоступна. Проверьте правила .stignore." :
    version ? "Ждём сверку содержимого на обоих устройствах." :
    "Текущая версия в истории пока не подтверждена. Проверьте папку, связь и правила исключений.";
  return <section className="storage-panel desktop-files local-import" aria-label="Добавление на этом компьютере">
    <h3>Добавить на этом компьютере</h3>
    {scope && <p>Папка «{scope.directory}» · {source.display_name}. Участник обмена · {peer.display_name}.</p>}
    {ticket && <>
      <strong>{ticket.filename} · {sizeLabel(ticket.size)}</strong>
      <p>SCC читает имена и проверяет поддерживаемые файлы до 15 МиБ в корне папки.
        Подпапки и ссылки не проверяются. {ticket.ignore_rules ? "В папке есть .stignore. " : ""}
        Правила .stignore могут исключить файл из обмена.</p>
      <label><input type="checkbox" checked={agree} onChange={event => setAgree(event.target.checked)} />
        Разрешаю один раз записать этот файл в «{ticket.directory}» для обмена с «{peer.display_name}»</label>
    </>}
    <div className="import-actions">
      {ticket ? <>
        <button type="button" className="btn primary" disabled={!agree || busy}
          onClick={() => void act("publish")}>Подтвердить запись</button>
        <button type="button" className="btn" disabled={busy} onClick={() => void act("cancel")}>Отменить</button>
      </> : scope ? <button type="button" className="btn primary" disabled={busy}
        onClick={() => void act("pick")}>Добавить файл</button> :
        <button type="button" className="btn" disabled={busy}
          onClick={() => void act("status")}>Проверить доступ</button>}
    </div>
    <span role="status">{busy ? "Ждём ответ приложения…" : message}</span>
    {last && !ticket && <div>
      <strong>Добавлено здесь · {last.filename}</strong>
      <p aria-live="polite">{detail}</p>
      {version && <button type="button" className="btn" onClick={() => onOpen(version.id)}>
        Открыть проверку копий</button>}
    </div>}
  </section>;
}
