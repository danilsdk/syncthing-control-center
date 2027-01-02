import { useEffect, useRef, useState } from "react";
import { localTime } from "../../deliveries/localTime";
import { sizeLabel } from "../../files/transfer";
import { isProviderError, type ApiProvider } from "../../provider";
import type { Group } from "./import";
import { offerFor, phases, previewFor, sourceFor, type Offer, type PeerCommand, type Source } from "./peer";

const errors: Record<string, string> = {
  source_offline: "Нет свежего подтверждения связи. Откройте SCC на втором компьютере.",
  source_window_required: "Запустите настольное приложение SCC на втором компьютере.",
  file_exists: "Такое имя уже занято. Выберите другую папку. Существующий файл сохранён.",
  shared_destination: "Выберите папку вне синхронизации, чтобы копия не попала к другим участникам.",
  transfer_busy: "Сначала завершите открытый запрос в другой папке или в настройках SCC.",
  insufficient_space: "Недостаточно места для копии.",
  unsupported_file: "Проверьте размер и формат файла.",
};
const pending = (item: Offer) => ["waiting", "channel", "staged", "publishing"].includes(item.phase);

type Props = { provider: ApiProvider; group: Group; refresh: () => void };

export function PeerTransfer({ provider, group, refresh }: Props) {
  const { peer, copy } = group;
  const [offer, setOffer] = useState<Offer>();
  const [source, setSource] = useState<Source>();
  const [selected, setSelected] = useState(0);
  const [busy, setBusy] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const [message, setMessage] = useState("");
  const active = useRef<AbortController | undefined>(undefined);
  const age = peer.last_observed_at ? Date.now() - Date.parse(peer.last_observed_at) : NaN;
  const online = peer.status === "online" && peer.observation_fresh && age >= 0 && age < 45_000;
  const file = source?.files[selected];

  async function run(command: PeerCommand) {
    if (active.current) return;
    const controller = new AbortController();
    const { signal } = controller;
    active.current = controller;
    const { action } = command;
    setBusy(true);
    setMessage("");
    try {
      const result = await provider.peerTransfer(command, signal);
      if (signal.aborted) return;
      if (action === "list") {
        if (!sourceFor(result, group)) throw new Error();
        setSource(result);
        setSelected(0);
      } else if (action === "send" || action === "fetch") {
        if (result === null) {
          setMessage("Выбор отменён.");
          return;
        }
        if (!source || !previewFor(result, group, source, command)) throw new Error();
        setSource(undefined);
        setOffer(result);
      } else if (action === "cancel") {
        if (result !== null) throw new Error();
        setOffer(undefined);
        setSource(undefined);
      } else if (result === null && action === "status") {
        if (offer || uncertain) setMessage("Запрос в этом сеансе не найден. Проверьте копии перед повтором.");
        setOffer(undefined);
      } else {
        if (!offerFor(result, group, offer) || (action === "confirm" && result.phase !== "waiting"))
          throw new Error();
        setOffer(result);
        setSource(undefined);
        if (result.phase === "written" && offer?.phase !== "written") refresh();
      }
      setUncertain(false);
    } catch (error) {
      if (signal.aborted) return;
      const specific = isProviderError(error) && Object.hasOwn(errors, error.code) && errors[error.code];
      const readOnly = action === "list" || (specific && (action === "send" || action === "fetch"));
      setSource(undefined);
      setUncertain(!readOnly);
      setMessage(specific || (readOnly ?
        "Нет доступа к источнику. Проверьте связь и контроль этой папки в настройках обоих компьютеров." :
        "Ответ не подтверждён. Проверьте состояние запроса. SCC не повторяет передачу."));
    } finally {
      if (active.current === controller) {
        active.current = undefined;
        setBusy(false);
      }
    }
  }

  // Reopening, polling and recovery after a dropped reply can only read the current request.
  useEffect(() => {
    void run({ action: "status", copy });
    return () => { active.current?.abort(); active.current = undefined; };
  }, [provider, copy]);
  useEffect(() => {
    if (!offer || busy || uncertain || (offer.phase !== "prepared" && !pending(offer))) return;
    const timer = setTimeout(() => void run({ action: "status", copy }), 2500);
    return () => clearTimeout(timer);
  }, [offer, busy, uncertain, copy]);

  return <section className="storage-panel desktop-files peer-files"
    aria-label="Разовая передача">
    <h3>Разовая передача · {peer.display_name}</h3>
    {offer ? <>
      <strong>{offer.filename} · {sizeLabel(offer.size)}</strong>
      <p>{offer.direction === "send" ?
        "Запись на «" + peer.display_name + "» в общую папку. Syncthing может передать файл участникам." :
        "Копия с «" + peer.display_name + "» в папку «" + offer.directory + "» на этом компьютере."}</p>
      <details><summary>Версия и устройство</summary>
        <p>SHA-256 · {offer.sha256}</p><p>Устройство · {offer.device}</p>
      </details>
      {!uncertain && <p role="status">{phases[offer.phase]}</p>}
      {!uncertain && <div className="import-actions">
        {offer.phase === "prepared" && <button type="button" className="btn primary" disabled={busy || !online}
          onClick={() => void run({ action: "confirm", id: offer.id })}>Запросить согласие</button>}
        {offer.phase !== "publishing" && <button type="button" className="btn" disabled={busy}
          onClick={() => void run({ action: "cancel", id: offer.id })}>
          {pending(offer) || offer.phase === "prepared" ? "Отменить передачу" : "Готово"}</button>}
      </div>}
    </> : !uncertain && <>
      <p>{online ? "Можно отправить один файл или получить отдельную копию. Каждый раз потребуется согласие на втором компьютере." :
        "Ждём устройство. После подключения проверьте доступ ещё раз."}</p>
      {source && online && <>
        <p>Папка группы · {source.directory}. Последняя связь · {localTime(source.observed_at)}.
          Поддерживаются фото, PDF и TXT до 15 МиБ в корне папки.</p>
        <button type="button" className="btn" disabled={busy}
          onClick={() => void run({ action: "send", operation: source.operation })}>Отправить файл на устройство</button>
        {file && source.scan_at ? <>
          <label>Файлы на устройстве · {localTime(source.scan_at)}
            <select value={selected} disabled={busy} onChange={event => setSelected(Number(event.target.value))}>
              {source.files.map((item, index) => <option key={item.filename} value={index}>
                {item.filename} · {sizeLabel(item.size)}
              </option>)}
            </select>
          </label>
          <button type="button" className="btn" disabled={busy}
            onClick={() => void run({ action: "fetch", operation: source.operation,
              filename: file.filename, sha256: file.sha256 })}>Получить копию в другую папку</button>
        </> : <p>Нет доступных файлов со свежим результатом проверки. Обновите список позже.</p>}
      </>}
      <button type="button" className="btn" disabled={!online || busy}
        onClick={() => void run({ action: "list", copy })}>{source ? "Обновить список" : "Проверить источник"}</button>
    </>}
    {uncertain && <button type="button" className="btn" disabled={busy}
      onClick={() => void run({ action: "status", copy })}>Проверить состояние запроса</button>}
    {message && <p role="status">{message}</p>}
  </section>;
}
