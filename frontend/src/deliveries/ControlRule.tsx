import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { isProviderError, type ApiProvider } from "../provider";
import type { DeviceAgent, DirectControlRule, StorageSettings } from "../types";
import { ResourceNotice, useResource, type OnFailure } from "../ui";
import { localTime, zone } from "./localTime";

type Props = {
  folderId: string;
  storage: StorageSettings;
  agents?: DeviceAgent[];
  provider: ApiProvider;
  onFailure: OnFailure;
  revision: number;
};

export function ControlRule(props: Props) {
  const { folderId, provider, onFailure, storage, revision } = props;
  const [updates, setUpdates] = useState(0);
  const refresh = () => setUpdates((count) => count + 1);
  const read = useCallback((signal: AbortSignal) => provider.controlRule(folderId, signal), [provider, folderId]);
  const rule = useResource(read, revision + updates, onFailure);
  const [notice, setNotice] = useState("");
  const data = rule.data;
  return (
    <details className="storage-panel file-scope copy-rule">
      <summary>Контроль новых файлов{data && data.storage_revision === storage.revision &&
        (data.required_device_ids.length ? " · включён" : " · без обязательных копий")}</summary>
      <p>Выберите, где проверять каждую новую версию. Центр продолжит контроль после закрытия панели. У прежних версий останутся свои условия.</p>
      <ResourceNotice resource={rule} onRetry={refresh} />
      {notice && <p role="status">{notice}</p>}
      {data && (data.storage_revision !== storage.revision ?
        <p>Изменился состав папки. Откройте её заново и проверьте устройства.</p> :
        <Editor {...props} key={data.revision} rule={data} onChange={() => setNotice("")}
          onReload={(message) => { setNotice(message); refresh(); }} />)}
    </details>
  );
}

function Editor({ rule, storage, agents, provider, folderId, onFailure, onChange, onReload }: Props & {
  rule: DirectControlRule;
  onChange: () => void;
  onReload: (message: string) => void;
}) {
  const [selected, setSelected] = useState(() => new Set(rule.required_device_ids));
  const [minutes, setMinutes] = useState(() => rule.minutes?.toString() ?? (selected.size ? "" : "60"));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  const choices = agents?.filter((item) => storage.members.some((member) => member.agent_id === item.agent_id) &&
    ["online", "offline"].includes(item.status)) ?? [];
  const invalid = [...selected].filter((id) => !choices.some((item) => item.device_id === id));
  const duration = selected.size && minutes ? Number(minutes) : null;
  const changed = selected.size !== rule.required_device_ids.length ||
    rule.required_device_ids.some((id) => !selected.has(id)) || rule.minutes !== duration;
  const valid = agents && !invalid.length && changed &&
    (duration === null || (Number.isInteger(duration) && duration > 0 && duration <= 43200));

  async function save(event: FormEvent) {
    event.preventDefault();
    if (busy || !valid) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setError("");
    try {
      const updated = await provider.controlRule(folderId, controller.signal,
        { ...rule, required_device_ids: [...selected], minutes: duration });
      const read = await provider.controlRule(folderId, controller.signal);
      if (controller.signal.aborted) return;
      const applied = read.revision === updated.revision && read.storage_revision === storage.revision &&
        read.minutes === duration && read.required_device_ids.length === selected.size &&
        read.required_device_ids.every((id) => selected.has(id));
      onReload(applied ? (selected.size ? "Правило сохранено для новых версий." : "Правило отключено.") :
        "Настройки изменились. Сверьте текущий выбор.");
    } catch (reason) {
      if (controller.signal.aborted) return;
      onFailure(reason);
      if (isProviderError(reason) && reason.status === 409)
        onReload("Правило уже изменилось. Проверьте обновлённые условия.");
      else setError("Сохранение не подтверждено. Перечитайте правило перед повтором.");
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <form onSubmit={save} onChange={onChange}>
      <fieldset className="storage-fields" disabled={busy || !agents}>
        <legend>Обязательные копии</legend>
        {choices.map((agent) => (
          <label key={agent.agent_id} className="file-consent">
            <input type="checkbox" checked={selected.has(agent.device_id)} onChange={(event) => {
              const next = new Set(selected);
              if (event.target.checked) next.add(agent.device_id);
              else next.delete(agent.device_id);
              setSelected(next);
            }} />
            {agent.display_name} · {agent.device_id.slice(-7)}{agent.status === "offline" && " · нет связи"}
          </label>
        ))}
        {agents && invalid.map((id) => (
          <label key={id} className="file-consent">
            <input type="checkbox" checked onChange={() => {
              const next = new Set(selected);
              next.delete(id);
              setSelected(next);
            }} /> Снимите отметку с недоступного устройства · {id}
          </label>
        ))}
        {selected.size ? <>
          <label>Срок после обнаружения, минут
            <input type="number" min={1} max={43200} value={minutes} placeholder="Без срока"
              onChange={(event) => setMinutes(event.target.value)} />
          </label>
          <div className="storage-actions">
            <button type="button" className="btn" onClick={() => { onChange(); setMinutes("60"); }}>Час</button>
            <button type="button" className="btn" onClick={() => { onChange(); setMinutes("1440"); }}>Сутки</button>
            <button type="button" className="btn" onClick={() => { onChange(); setMinutes(""); }}>Без срока</button>
          </div>
          <p>Часовой пояс · {zone}{duration && duration > 0 && duration <= 43200 ?
            " · Для файла, замеченного сейчас, срок " + localTime(new Date(Date.now() + duration * 60000).toISOString()) : ""}</p>
        </> : <p>Без обязательных устройств центр продолжит сверку, но не назначит срок.</p>}
        <button type="submit" className="btn primary" disabled={!valid}>
          {selected.size || !rule.required_device_ids.length ? "Сохранить для новых файлов" : "Отключить правило"}
        </button>
      </fieldset>
      {error && <p role="alert">{error} <button type="button" className="btn" onClick={() => onReload("")}>Перечитать правило</button></p>}
    </form>
  );
}
