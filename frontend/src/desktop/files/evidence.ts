import type { DeliveryRecipient, DeliveryVersion, DeviceAgent } from "../../types";

export function folderAccess(agent: DeviceAgent | undefined, folderId: string, now: number) {
  const age = agent?.last_observed_at ? now - Date.parse(agent.last_observed_at) : NaN;
  const fresh = agent?.status === "online" && agent.observation_fresh && age >= 0 && age < 45_000;
  const allowed = agent?.folders.some(item => item.folder_id === folderId && item.allow_files);
  const observed = fresh && allowed && agent?.observation?.folders.find(item => item.folder_id === folderId);
  return {
    connection: !agent ? "Служба не подтверждена" :
      agent.status === "revoked" ? "Доступ отозван" : agent.status === "offline" ? "Нет связи" :
      fresh ? "На связи" : "Нет свежих данных",
    verify: !!observed && observed.can_verify_files === true,
    transfer: !!observed && observed.can_transfer_files === true,
  };
}

export function copyStatus(version: DeliveryVersion, recipient: DeliveryRecipient,
  agent: DeviceAgent | undefined, folderId: string, checked: Set<string>, now: number) {
  const check = recipient.content_check;
  if (version.ended_at !== null || !version.evidence_supported || !agent ||
      agent.device_id !== recipient.device_id || agent.status === "revoked") return "Сверка недоступна";
  if (agent.status === "offline" || recipient.state === "offline") return "Ждём устройство";
  if (recipient.state === "stale" || !folderAccess(agent, folderId, now).verify) return "Сверка недоступна";
  if (check?.result === "mismatch") return "Обнаружено различие";
  if (check?.result === "match" && check.current && checked.has(recipient.device_id))
    return "Содержимое совпало";
  return check?.result === "unavailable" ? "Сверка недоступна" : "Ждём сверку";
}
