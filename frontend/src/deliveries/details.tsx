import { useEffect, useRef, useState, type FormEvent } from "react";
import type { ApiProvider } from "../provider";
import type { DeliveryPolicy, DeliveryRecipient, DeliveryVersion } from "../types";
import { formatTime, type OnFailure } from "../ui";

const stateLabels: Record<DeliveryRecipient["state"], string> = {
  available: "Полная копия по данным Syncthing",
  waiting: "Ожидаем подтверждение полной версии",
  paused: "Синхронизация на паузе",
  offline: "Нет связи с устройством",
  stale: "Нет свежего наблюдения",
};

const evidenceLabels: Record<DeliveryPolicy["required_evidence"], string> = {
  syncthing: "Наблюдение Syncthing",
  device_bytes: "Сверка байтов на устройстве",
};

type Props = {
  version: DeliveryVersion;
  sourceId?: string;
  deviceNames: Map<string, string>;
  configuredPeers?: string[];
  folderId: string;
  provider: ApiProvider;
  onFailure: OnFailure;
  onRefresh: () => void;
  onOpenVersion: (id: string) => void;
};

export function DeliveryDetails(props: Props) {
  const { version, sourceId, deviceNames, configuredPeers, onOpenVersion } = props;
  const [editing, setEditing] = useState(false);
  const source = version.recipients.find((recipient) => recipient.device_id === sourceId);
  const peers = version.recipients.filter((recipient) => recipient !== source);
  const required = version.recipients.filter((recipient) => recipient.required);
  const remaining = peers.filter((recipient) => !recipient.required);
  const canEdit = version.ended_at === null && configuredPeers !== undefined;
  const names = (recipient: DeliveryRecipient) =>
    deviceNames.get(recipient.device_id) ?? recipient.device_id;

  function observations(devices: DeliveryRecipient[]) {
    return (
      <ul className="delivery-observations">
        {devices.map((recipient) => (
          <li key={recipient.device_id}>
            <strong>{names(recipient)}</strong>
            <p>{stateLabels[recipient.state]}</p>
            <p>Наблюдение {formatTime(recipient.observed_at, "medium")}</p>
            <p>{recipient.confirmed_at && recipient.evidence === "syncthing"
              ? "Подтверждение Syncthing " + formatTime(recipient.confirmed_at, "medium")
              : "Подтверждения пока нет"}</p>
          </li>
        ))}
      </ul>
    );
  }

  return (
    <div className="file-delivery">
      <h3>Доставка этой версии</h3>
      <dl className="delivery-meta">
        <div>
          <dt>Добавлен</dt>
          <dd>{version.source === "web" ? "Из панели" : "С устройства"} · {formatTime(version.discovered_at)}</dd>
        </div>
        <div>
          <dt>Срок</dt>
          <dd>{version.deadline_at ? formatTime(version.deadline_at, "medium") : "Не задан"}</dd>
        </div>
        <div>
          <dt>Требуемая проверка</dt>
          <dd>{evidenceLabels[version.required_evidence]}</dd>
        </div>
      </dl>
      {version.deadline_missed && <p className="delivery-warning" role="status">Срок пропущен.</p>}
      {!version.evidence_supported && <p className="delivery-warning">Требуемая проверка пока недоступна.</p>}
      {version.ended_at && <p>Архивная версия · последние наблюдения до {formatTime(version.ended_at)}</p>}
      {version.previous_id && (
        <button type="button" className="text-link" onClick={() => onOpenVersion(version.previous_id!)}>
          Предыдущая версия
        </button>
      )}
      <div className="delivery-group">
        <strong>Обязательные получатели</strong>
        {required.length ? observations(required) : <p>Не назначены.</p>}
      </div>
      {!!remaining.length && (
        <div className="delivery-group">
          <strong>Другие участники</strong>
          {observations(remaining)}
        </div>
      )}
      {!peers.length && <p>Нет наблюдений по получателям.</p>}
      {source && !source.required && (
        <div className="delivery-group">
          <strong>Наблюдение на серверной копии</strong>
          {observations([source])}
        </div>
      )}
      {canEdit && (editing ? (
        <DeliveryPolicyForm
          {...props}
          configuredPeers={configuredPeers}
          onClose={() => setEditing(false)}
        />
      ) : (
        <button type="button" className="btn" onClick={() => setEditing(true)}>
          Настроить контроль
        </button>
      ))}
    </div>
  );
}

function DeliveryPolicyForm({
  version,
  sourceId,
  deviceNames,
  configuredPeers,
  folderId,
  provider,
  onFailure,
  onRefresh,
  onClose,
}: Props & { configuredPeers: string[]; onClose: () => void }) {
  const [initialDeadline] = useState(version.deadline_at);
  const [deadline, setDeadline] = useState(() => initialDeadline?.slice(0, 19) ?? "");
  const [evidence, setEvidence] = useState(version.required_evidence);
  const [selected, setSelected] = useState(
    () => new Set(version.recipients.filter((recipient) => recipient.required).map((recipient) => recipient.device_id)),
  );
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const lifetime = useRef<AbortController>(null);
  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    return () => controller.abort();
  }, []);
  const available = new Set(configuredPeers);
  const options = version.recipients.filter((device) =>
    (device.device_id !== sourceId && available.has(device.device_id)) || device.required,
  );

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const signal = lifetime.current?.signal;
    if (saving || !signal || signal.aborted) return;
    const date = deadline && new Date(deadline + "Z");
    if (date && !Number.isFinite(date.getTime())) {
      setError("Укажите допустимое время UTC.");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const saved = await provider.saveDeliveryPolicy(folderId, version.id, {
        required_device_ids: [...selected],
        deadline_at: deadline === (initialDeadline?.slice(0, 19) ?? "") ? initialDeadline : date ? date.toISOString() : null,
        required_evidence: evidence,
      }, signal);
      if (saved.id !== version.id || saved.sha256 !== version.sha256)
        throw new Error("Сервер вернул политику другой версии.");
      if (!signal.aborted) {
        onRefresh();
        onClose();
      }
    } catch (reason) {
      if (!signal.aborted) {
        onFailure(reason);
        onRefresh();
        setError(reason instanceof Error ? reason.message : "Не удалось сохранить контроль доставки.");
      }
    } finally {
      if (!signal.aborted) setSaving(false);
    }
  }

  return (
    <form className="delivery-editor" onSubmit={(event) => void save(event)}>
      <fieldset disabled={saving}>
        <legend>Обязательные получатели</legend>
        {options.length ? options.map((device) => (
          <label key={device.device_id} className="file-consent">
            <input type="checkbox" checked={selected.has(device.device_id)}
              disabled={!available.has(device.device_id) && !selected.has(device.device_id)}
              onChange={(event) => {
                const checked = event.target.checked;
                setSelected((before) => {
                  const after = new Set(before);
                  if (checked) after.add(device.device_id);
                  else after.delete(device.device_id);
                  return after;
                });
              }} />
            {deviceNames.get(device.device_id) ?? device.device_id}
          </label>
        )) : <p>Пока нет наблюдаемых получателей.</p>}
      </fieldset>
      <label>
        Срок (UTC)
        <input type="datetime-local" step="1" value={deadline} disabled={saving}
          onChange={(event) => setDeadline(event.target.value)} />
      </label>
      <label>
        Вид подтверждения
        <select value={evidence} disabled={saving}
          onChange={(event) => setEvidence(event.target.value as DeliveryPolicy["required_evidence"])}>
          <option value="syncthing">{evidenceLabels.syncthing}</option>
          <option value="device_bytes">{evidenceLabels.device_bytes}</option>
        </select>
      </label>
      {error && <p className="delivery-warning" role="alert">{error}</p>}
      <div className="file-queue-actions">
        <button type="submit" className="btn primary" disabled={saving}>Сохранить контроль</button>
        <button type="button" className="btn" disabled={saving} onClick={onClose}>Закрыть</button>
      </div>
    </form>
  );
}
