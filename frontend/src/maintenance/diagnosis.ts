import type { Node } from "../types";
import { deviceStatus, type Maintenance } from "./contract";

export const problems = {
  session: "Нет локальной сессии. Запустите SCC на компьютере центра и откройте панель из мастера.",
  denied: "Доступ закрыт. Возможно, сессия мастера завершилась. Откройте SCC заново и войдите как владелец.",
  starting: "Центр ещё не готов. Проверьте запуск в мастере.",
  unavailable: "Служба обслуживания недоступна. Проверьте базу и службы в мастере.",
  offline: "Нет связи с мастером. Проверьте, запущен ли SCC, и повторите чтение.",
  invalid: "Не удалось проверить состояние центра. Повторите чтение.",
};
export type Problem = keyof typeof problems;

export function summarize(nodes: Node[] | undefined) {
  if (!nodes) return;
  const counts = { ok: 0, disabled: 0, stale: 0, unreachable: 0, error: 0, unknown: 0 };
  for (const node of nodes) {
    switch (deviceStatus(node)) {
      case "ok": counts.ok++; break;
      case "disabled": counts.disabled++; break;
      case "stale": counts.stale++; break;
      case "unreachable": counts.unreachable++; break;
      case "identity_mismatch":
      case "invalid_response":
      case "auth_error": counts.error++; break;
      default: counts.unknown++;
    }
  }
  return counts;
}

export type Observation = {
  checked: string;
  problem?: Problem;
  data?: Maintenance;
  devices: ReturnType<typeof summarize>;
};

export function recommendations({ data, devices }: Observation) {
  const tips: string[] = [];
  if (data) {
    if (!data.database_ready) tips.push("База не ответила. Проверьте запуск базы в мастере.");
    if (!data.worker_alive) tips.push("Исполнитель не отвечает. Применение расписаний не подтверждено. Проверьте запуск SCC.");
    if (!data.alerts_alive) tips.push("Служба уведомлений не отвечает. До восстановления проверяйте события вручную.");
    if (data.copies.manual === null || data.copies.update === null)
      tips.push("Файл копии недоступен. Проверьте доступ к диску и профилю центра.");
    if (!data.queued && !data.copies.manual && !data.copies.update && data.database_ready)
      tips.push("Доступных копий пока нет. Запланируйте первую копию перед изменением настроек.");
  }
  if (!devices) tips.push("Состояние устройств неизвестно. Повторите чтение реестра после восстановления связи.");
  else {
    if (devices.unreachable) tips.push("Нет связи с устройством. Проверьте его подключение к сети и запуск Syncthing или службы SCC.");
    if (devices.stale || devices.unknown) tips.push("Свежих данных о части устройств нет. Проверьте службы на этих компьютерах и повторите чтение.");
    if (devices.error) tips.push("Проверка устройства не прошла. В разделе «Устройства» проверьте доступ и соответствие подключения.");
  }
  return tips;
}

function copyStatus(value?: string | null) {
  if (value === undefined) return "нет";
  return value === null ? "архив недоступен" : "есть";
}

// Build from fixed phrases, counters and the panel's own check time.
// Never serialize a response, a node, an exception or an authentication object.
export function report({ checked, problem, data, devices }: Observation) {
  const lines = ["Диагностика SCC", "Проверка · " + new Date(checked).toISOString(), ""];
  if (!data || problem) {
    lines.push(problems[problem ?? "invalid"], "Службы, очередь и копии не проверены.");
  } else {
    const service = (alive: boolean) => alive ? "работает" : "нет ответа";
    lines.push(
      "База данных — " + service(data.database_ready),
      "Расписания — " + service(data.worker_alive),
      "Уведомления — " + service(data.alerts_alive),
      "Копия по запросу — " + copyStatus(data.copies.manual),
      "Копия перед обновлением — " + copyStatus(data.copies.update),
      "Очередь — " + (data.queued ? "ожидает запуска" : "пуста"),
    );
  }
  lines.push("", "Устройства");
  if (devices) {
    lines.push(
      "Доступны — " + devices.ok,
      "Нет связи — " + devices.unreachable,
      "Данные устарели — " + devices.stale,
      "Ошибка проверки — " + devices.error,
      "Отключены — " + devices.disabled,
      "Состояние неизвестно — " + devices.unknown,
    );
  } else lines.push("Реестр недоступен");
  return lines.join("\n");
}
