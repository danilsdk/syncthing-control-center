import { useCallback } from "react";
import { PageLink } from "../navigation";
import type { ApiProvider } from "../provider";
import type { DeliveryAlert, NotificationReceipt } from "../types";
import { formatTime, ResourceNotice, useResource, type OnFailure } from "../ui";
import "./alerts.css";

const reasons: Record<DeliveryAlert["reason"], string> = {
  offline: "Нет связи с получателем",
  source_offline: "Нет связи с источником",
  paused: "Синхронизация на паузе",
  scheduled_pause: "Действует плановая пауза",
  waiting: "Получатель ещё не подтвердил версию",
  unknown: "Нет свежего подтверждения состояния",
  evidence_unavailable: "Недоступна требуемая независимая проверка",
};
const states: Record<DeliveryAlert["state"], string> = {
  delayed: "Задержка",
  at_risk: "Срок под угрозой",
  planned: "Плановая пауза",
  unknown: "Неопределённое состояние",
};
const actions: Record<DeliveryAlert["reason"], string> = {
  offline: "Включите устройство получателя и проверьте сеть.",
  source_offline: "Включите компьютер с исходной версией файла.",
  paused: "Проверьте паузу в карточке папки.",
  scheduled_pause: "Дождитесь следующего окна обмена по расписанию.",
  waiting: "Оставьте оба компьютера включёнными до завершения сверки.",
  unknown: "Проверьте связь со службой и дождитесь свежих данных.",
  evidence_unavailable:
    "Проверьте разрешение на контроль версий на устройстве.",
};
const details: Record<
  NonNullable<DeliveryAlert["detail"]>,
  [string, string]
> = {
  mismatch: [
    "Байты копий не совпали",
    "Сравните версии на устройствах. Сохраните обе до выяснения причины.",
  ],
  changing: [
    "Файл ещё меняется",
    "Завершите запись и дождитесь повторного обхода папки.",
  ],
  access: [
    "Нет доступа к проверке версии",
    "Проверьте разрешение на устройстве.",
  ],
  scan: ["Нет свежего обхода папки", "Проверьте доступ службы к папке."],
  source_stale: [
    "Нет свежих данных источника",
    "Проверьте службу на исходном компьютере.",
  ],
};
export const receiptStates: Record<NotificationReceipt["state"], string> = {
  pending: "В очереди",
  sent: "Принято каналом",
  cancelled: "Отменено",
  failed: "Отправка не подтверждена",
};

function duration(seconds: number | null) {
  if (seconds === null) return "Неизвестна";
  const minutes = Math.floor(seconds / 60);
  if (!minutes) return "Меньше минуты";
  const hours = Math.floor(minutes / 60);
  if (hours >= 24) return `${Math.floor(hours / 24)} д ${hours % 24} ч`;
  return hours ? `${hours} ч ${minutes % 60} мин` : `${minutes} мин`;
}

export function DeliveryAlerts({
  folder,
  scoped = false,
  provider,
  revision,
  onFailure,
  onRefresh,
}: {
  folder: { id: string; label: string };
  scoped?: boolean;
  provider: ApiProvider;
  revision: number;
  onFailure: OnFailure;
  onRefresh: () => void;
}) {
  const load = useCallback(
    (signal: AbortSignal) =>
      scoped
        ? provider.notificationAlerts(folder.id, signal)
        : provider.folderAlerts(folder.id, signal),
    [folder.id, provider, scoped],
  );
  const resource = useResource(load, revision, onFailure, true);
  const items = resource.data?.items ?? [];
  const journal = resource.data?.journal ?? [];
  return (
    <details
      className="alert-folder"
      open={scoped || !!(items.length || journal.length) || undefined}
    >
      <summary>
        {scoped ? "Задержки доставки" : folder.label}{" "}
        {items.length > 0 && <span>Наблюдений · {items.length}</span>}
      </summary>
      <ResourceNotice resource={resource} onRetry={onRefresh} />
      {resource.data && !items.length && (
        <p>Текущих задержек по доступным наблюдениям нет.</p>
      )}
      {items.length > 0 && (
        <ul className="alert-items">
          {items.map((item) => (
            <li key={item.id}>
              <strong>
                {item.overdue ? "Срок пропущен" : states[item.state]}
              </strong>
              <p>
                {(item.detail && details[item.detail]?.[0]) ||
                  reasons[item.reason]}
              </p>
              {!scoped && (
                <p className="alert-action">
                  {(item.detail && details[item.detail]?.[1]) ||
                    actions[item.reason]}
                </p>
              )}
              {item.original_result?.status === "missed" && (
                <p>
                  Первоначальный срок пропущен ·{" "}
                  {formatTime(item.original_result.deadline_at)} UTC
                </p>
              )}
              <dl className="alert-fields">
                {!scoped && (
                  <div>
                    <dt>Устройство</dt>
                    <dd>
                      {item.device_name ?? item.device_id ?? "Не определено"}
                    </dd>
                  </div>
                )}
                <div>
                  <dt>С обнаружения версии</dt>
                  <dd>{duration(item.elapsed_seconds)}</dd>
                </div>
                <div>
                  <dt>Срок, UTC</dt>
                  <dd>
                    {item.deadline_at
                      ? formatTime(item.deadline_at)
                      : "Не задан"}
                  </dd>
                </div>
              </dl>
              {!scoped && item.version_id && (
                <PageLink
                  className="text-link"
                  to={`/files/${encodeURIComponent(folder.id)}?version=${encodeURIComponent(item.version_id)}`}
                >
                  Проверить копии этой версии →
                </PageLink>
              )}
            </li>
          ))}
        </ul>
      )}
      {!scoped && (
        <PageLink
          className="text-link"
          to={`/folders/${encodeURIComponent(folder.id)}`}
        >
          Состояние папки и уведомления →
        </PageLink>
      )}
      {resource.data && (scoped || journal.length > 0) && (
        <details className="alert-journal" open={scoped || undefined}>
          <summary>Журнал уведомлений</summary>
          {!journal.length && (
            <p>Пока нет записей о задержках и восстановлении.</p>
          )}
          <ul className="alert-items">
            {journal.map((entry) => (
              <li key={entry.id}>
                {entry.kind === "delivery_recovered"
                  ? "Доставка восстановлена"
                  : "Обнаружена задержка"}
                <p>
                  {formatTime(entry.created_at)} UTC ·{" "}
                  {entry.state === "pending" && resource.data?.desktop_enabled === false
                    ? "Только в журнале"
                    : receiptStates[entry.state]}
                </p>
              </li>
            ))}
          </ul>
        </details>
      )}
    </details>
  );
}
