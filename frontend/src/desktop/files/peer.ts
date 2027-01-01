import { MAX_SIZE } from "../../files/transfer";
import type { Group } from "./import";

export type PeerCommand =
  | { action: "list" | "status"; copy: string }
  | { action: "send"; operation: string }
  | { action: "fetch"; operation: string; filename: string; sha256: string }
  | { action: "confirm" | "cancel"; id: string };

type Version = { filename: string; size: number; sha256: string };
export type Source = {
  phase: "available"; operation: string; copy: string; directory: string;
  local_device: string; peer_device: string; files: Version[];
  observed_at: string; scan_at: string | null; read: false; write: false; verified: false;
};

export const phases = {
  prepared: "Проверьте выбор. Второй участник сможет разрешить или отклонить запрос в окне SCC.",
  waiting: "Ждём решения на втором компьютере. С момента выбора файла есть две минуты.",
  channel: "Открываем защищённое соединение…",
  staged: "Проверяем содержимое перед сохранением…",
  publishing: "Ждём подтверждения записи. Не повторяйте запрос.",
  written: "Файл записан и прочитан на устройстве. Сверка остальных копий отображается отдельно.",
  saved: "Копия сохранена на этом компьютере. Содержимое проверено.",
  decline: "На втором компьютере отклонили запрос.",
  cancelled: "Разрешение больше не действует.",
  expired: "Время запроса истекло. Проверьте копии перед новой передачей.",
  failed: "Передача не подтверждена. Проверьте файл, соединение и права.",
  unknown: "Результат записи неизвестен. Проверьте папку перед повтором.",
};
export type Offer = Version & {
  phase: keyof typeof phases; id: string; operation: string; copy: string; device: string;
  direction: "send" | "fetch"; directory: string; verified: false;
};

function name(value: unknown): value is string {
  return typeof value === "string" && !!value && value !== "." && value !== ".." &&
    value.length <= 255 && !/[\\/\p{Cf}\p{Cc}]/u.test(value);
}
function version(item: Version) {
  return name(item?.filename) && !item.filename.startsWith(".") &&
    /\.(jpe?g|png|heic|heif|webp|pdf|txt)$/i.test(item.filename) &&
    typeof item.sha256 === "string" && /^[a-f0-9]{64}$/.test(item.sha256) &&
    Number.isInteger(item.size) && item.size > 0 && item.size <= MAX_SIZE;
}
const operation = (id: string) => typeof id === "string" &&
  /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(id);

export function sourceFor(value: unknown, group: Group): value is Source {
  const item = value as Source;
  return item?.phase === "available" && item.copy === group.copy &&
    item.local_device === group.source.device_id && item.peer_device === group.peer.device_id &&
    item.local_device !== item.peer_device && operation(item.operation) && name(item.directory) &&
    item.read === false && item.write === false && item.verified === false &&
    Array.isArray(item.files) && item.files.every(version) &&
    new Set(item.files.map(f => f.filename)).size === item.files.length &&
    typeof item.observed_at === "string" && Number.isFinite(Date.parse(item.observed_at)) &&
    ((!item.files.length && item.scan_at === null) ||
      (typeof item.scan_at === "string" && Number.isFinite(Date.parse(item.scan_at))));
}

export function offerFor(value: unknown, group: Group, previous?: Offer): value is Offer {
  const item = value as Offer;
  return item?.copy === group.copy && operation(item.operation) && item.device === group.peer.device_id &&
    typeof item.id === "string" && /^[a-f0-9]{32}$/.test(item.id) && name(item.directory) &&
    typeof item.phase === "string" && Object.hasOwn(phases, item.phase) && item.verified === false &&
    (item.direction === "send" || item.direction === "fetch") &&
    (item.phase !== "written" || item.direction === "send") &&
    (item.phase !== "saved" || item.direction === "fetch") &&
    version(item) && (!previous || (item.id === previous.id && item.operation === previous.operation &&
      item.direction === previous.direction && item.directory === previous.directory &&
      item.filename === previous.filename && item.sha256 === previous.sha256 && item.size === previous.size));
}

export function previewFor(value: unknown, group: Group, source: Source, command: PeerCommand): value is Offer {
  if (!offerFor(value, group) || value.phase !== "prepared" || value.operation !== source.operation ||
      value.direction !== command.action) return false;
  if (command.action === "send") return value.directory === source.directory;
  return command.action === "fetch" && value.filename === command.filename && value.sha256 === command.sha256 &&
    source.files.some(f => f.filename === value.filename && f.sha256 === value.sha256 && f.size === value.size);
}
