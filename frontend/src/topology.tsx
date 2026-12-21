import { Icon } from "./icons";
import { folderPath, rulePath } from "./identity";
import { PageLink } from "./navigation";
import { NextWindows } from "./planner";
import type {
  Folder,
  FolderParticipant,
  FolderTopology,
  Node,
  Rule,
} from "./types";
import { Badge, formatTime, statusLabel } from "./ui";
import "./topology.css";

const modes = {
  sendreceive: "Обмен в обе стороны",
  sendonly: "Только отправка",
  receiveonly: "Только получение",
  receiveencrypted: "Получение с шифрованием",
};
const relations = {
  anchor: "Выбранная копия",
  confirmed: "Связь подтверждена",
  incomplete: "Неполные данные",
  ambiguous: "Неоднозначная связь",
};
const errors: Record<string, string> = {
  timeout: "Истекло время ожидания",
  unreachable: "Нет связи с устройством",
  auth_error: "Ошибка доступа",
  not_found: "Папка не найдена",
  invalid_response: "Некорректный ответ",
  identity_mismatch: "Изменился Device ID",
  session_changed: "Сменилась сессия Syncthing",
  internal_error: "Ошибка при чтении очереди",
};

export function copyHistory(node_id: string, folder_id: string) {
  return "/history/commands?" + new URLSearchParams({ node_id, folder_id });
}

function unavailableReason(copy: FolderParticipant, node?: Node) {
  if (!copy.node_id) return "Нет регистрации";
  if (copy.present === false) return "Папка отсутствует";
  if (!copy.folder_id) return "Копия не найдена";
  if (node?.enabled === false) return "Узел отключён";
  if (copy.api_status && copy.api_status !== "ok")
    return statusLabel(copy.api_status);
  if (copy.is_stale || !copy.config_observed_at || copy.api_status !== "ok")
    return "Нет свежих данных";
}

function Pause({ copy, node }: { copy: FolderParticipant; node?: Node }) {
  const reason = unavailableReason(copy, node);
  if (reason)
    return (
      <>
        <Badge value="stale" label={reason} />
        {copy.config_observed_at && copy.actual_paused != null && (
          <small>
            Пауза была {copy.actual_paused ? "включена" : "выключена"}
          </small>
        )}
      </>
    );
  if (copy.actual_paused == null)
    return <Badge value="unknown" label="Неизвестна" />;
  return copy.actual_paused ? (
    <span className="copy-paused">
      <Icon name="pause" /> Включена
    </span>
  ) : (
    <Badge value="ok" label="Выключена" />
  );
}

function Queue({ copy }: { copy: FolderParticipant }) {
  const error = copy.runtime_error_code;
  const bytes =
    error ||
    !copy.present ||
    copy.api_status !== "ok" ||
    !copy.runtime_observed_at
      ? null
      : copy.need_bytes;
  return (
    <>
      {bytes == null ? "Неизвестна" : bytes.toLocaleString("ru") + " байт"}
      {error ? (
        <small className="copy-issue">
          {errors[error] ?? "Ошибка чтения"} · {error}
        </small>
      ) : copy.pull_errors ? (
        <small className="copy-issue">
          Ошибок получения — {copy.pull_errors}
        </small>
      ) : copy.runtime_state === "error" ? (
        <small className="copy-issue">Ошибка синхронизации</small>
      ) : null}
      {bytes != null && copy.runtime_observed_at && (
        <small>{formatTime(copy.runtime_observed_at, "medium")}</small>
      )}
    </>
  );
}

function WindowCell({ folder, rules }: { folder?: Folder; rules?: Rule[] }) {
  if (!folder || !rules) return <>Нет данных</>;
  const rule = rules.find((r) => r.folder_id === folder.id && r.enabled);
  if (!rule && !folder.active_rule_id) return <>Без расписания</>;
  if (!rule || rule.id !== folder.active_rule_id) return <>Нет данных</>;
  return (
    <PageLink to={rulePath(rule.id)} className="copy-window">
      <NextWindows rule={rule} />
      <small>{rule.timezone}</small>
    </PageLink>
  );
}

export function FolderMap({
  topology,
  folders,
  nodes,
  rules,
}: {
  topology: FolderTopology;
  folders: Folder[];
  nodes: Node[];
  rules?: Rule[];
}) {
  const peers = topology.participants.filter(
    (p) => p.relationship === "confirmed",
  );
  return (
    <section className="panel folder-map" aria-labelledby="copies-title">
      <header>
        <h2 id="copies-title">Копии на устройствах</h2>
        <span>
          {peers.length
            ? "Других подтверждённых копий · " + peers.length
            : "Нет других подтверждённых копий"}
        </span>
      </header>
      <table aria-labelledby="copies-title">
        <thead>
          <tr>
            <th scope="col">Устройство</th>
            <th scope="col">Режим и проверка</th>
            <th scope="col">Пауза</th>
            <th scope="col">Очередь</th>
            <th scope="col">Следующее окно</th>
            <th scope="col">
              <span className="only-reader">История</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {topology.participants.map((copy) => {
            const node = nodes.find((n) => n.id === copy.node_id);
            const folder = folders.find(
              (f) =>
                f.id === copy.folder_id &&
                f.node_id === copy.node_id &&
                f.syncthing_folder_id === topology.syncthing_folder_id,
            );
            const name =
              copy.display_name || copy.device_id || "Неизвестное устройство";
            const linked =
              copy.relationship === "confirmed" &&
              copy.present &&
              folder?.present;
            const checked =
              copy.config_observed_at ?? copy.topology_observed_at;
            return (
              <tr
                key={copy.node_id ?? copy.device_id}
                data-relation={copy.relationship}
              >
                <th scope="row">
                  {linked ? (
                    <PageLink to={folderPath(folder)}>
                      {name} <Icon name="diagonal" />
                    </PageLink>
                  ) : (
                    name
                  )}
                  <small>{relations[copy.relationship]}</small>
                </th>
                <td data-label="Режим и проверка">
                  {copy.mode ? modes[copy.mode] : "Режим неизвестен"}
                  <small>{formatTime(checked, "medium")}</small>
                </td>
                <td data-label="Пауза">
                  <Pause copy={copy} node={node} />
                  {folder?.active_rule_id && folder.desired_paused != null && (
                    <small>
                      По правилу · {folder.desired_paused ? "пауза" : "обмен"}
                    </small>
                  )}
                </td>
                <td data-label="Очередь">
                  <Queue copy={copy} />
                </td>
                <td data-label="Следующее окно">
                  <WindowCell folder={folder} rules={rules} />
                </td>
                <td>
                  {copy.node_id && copy.folder_id && (
                    <PageLink
                      className="text-link"
                      to={copyHistory(copy.node_id, copy.folder_id)}
                      aria-label={"История · " + name}
                    >
                      <Icon name="history" /> История
                    </PageLink>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}
