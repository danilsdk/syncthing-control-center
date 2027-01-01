import { localTime } from "../../deliveries/localTime";
import { endpoint } from "../../storage/direct-connection";
import type { DeliveryVersion, DeviceAgent, StorageSettings } from "../../types";
import { copyStatus, folderAccess } from "./evidence";
import "./device-files.css";

type Props = { storage: StorageSettings; agents?: DeviceAgent[]; folderId: string; now: number };

export function DeviceFiles({ storage, agents, folderId, now }: Props) {
  return <section className="file-scope storage-panel desktop-files">
    <h2>Файлы на устройствах</h2>
    <p>Для обычного обмена поместите файл в папку Syncthing на одном из компьютеров группы.
      Добавление из SCC требует отдельного разрешения на каждый файл.</p>
    <h3>Участники и права</h3>
    <ul>{storage.members.map(member => {
      const agent = agents?.find(item => item.agent_id === member.agent_id);
      const rights = folderAccess(agent, folderId, now);
      const source = member.agent_id === storage.source_agent_id;
      const channel = member.browser_origin && member.browser_origin.startsWith("https:") &&
        endpoint(member.browser_origin);
      return <li key={member.agent_id}>
        <strong>{agent?.display_name || "Участник без данных"}{source && " · Источник"}</strong>
        <span>{rights.connection} · {rights.verify ? "Сверка разрешена" : "Сверка недоступна"}</span>
        {source && <span>Веб-доступ · {!rights.transfer ? "Право передачи не подтверждено" : !channel ?
          "Источник HTTPS не настроен" : "Источник HTTPS настроен, доверие для операции не подтверждено"}</span>}
      </li>;
    })}</ul>
    <p>Разовая передача между приложениями SCC требует согласия на втором компьютере.
      Настройки веб-доступа на неё и на обычный обмен Syncthing не влияют.</p>
    <details><summary>Какие файлы проверяет SCC</summary>
      <p>Для контроля служба читает каталог и содержимое поддерживаемых файлов до 15 МиБ
        в корне папки. Подпапки и ссылки не проверяются. Правила .stignore могут исключить
        файл из обмена. Права наблюдения и паузы не разрешают запись.</p>
    </details>
  </section>;
}

export function CopyChecks({ version, checked, safe, agents, storage, folderId, now }: Props & {
  version: DeliveryVersion; checked: Set<string>; safe: boolean;
}) {
  const members = new Set(storage.members.map(member => member.agent_id));
  return <section className="desktop-files copy-readiness" aria-label="Сверка этой версии">
    <small>{version.source === "local" ? "Обнаружено в папке" : "Записано из панели"}
      {" · "}{localTime(version.discovered_at)}</small>
    <strong>Сверено копий · {checked.size}</strong>
    {!version.evidence_supported && <p>Для этой версии сверка недоступна.</p>}
    <ul>{version.recipients.map(recipient => {
      const agent = agents?.find(item => members.has(item.agent_id) && item.device_id === recipient.device_id);
      const status = copyStatus(version, recipient, agent, folderId, checked, now);
      const confirmed = recipient.content_check?.verified_at;
      return <li key={recipient.device_id}>
        <strong>{agent?.display_name || "Участник без данных"}{recipient.required && " · Обязательный"}</strong>
        <span>{status}</span>
        {confirmed && <small>Последнее совпадение · {localTime(confirmed)}</small>}
      </li>;
    })}</ul>
    <p>{safe ? "Для этой версии есть независимая копия. Перед выключением проверьте остальные файлы." :
      "Пока оставьте источник включённым."}</p>
  </section>;
}
