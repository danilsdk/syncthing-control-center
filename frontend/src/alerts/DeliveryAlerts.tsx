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
export const receiptStates: Record<NotificationReceipt["state"], string> = {
  pending: "В очереди",
  sent: "Принято каналом",
  cancelled: "Отменено",
  failed: "Сбой доставки",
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
  provider,
  revision,
  onFailure,
  onRefresh,
}: {
  folder: { id: string; label: string };
  provider: ApiProvider;
  revision: number;
  onFailure: OnFailure;
  onRefresh: () => void;
}) {
  const load = useCallback(
    (signal: AbortSignal) => provider.folderAlerts(folder.id, signal),
    [folder.id, provider],
  );
  const resource = useResource(load, revision, onFailure, true);
  const items = resource.data?.items ?? [];
  const journal = resource.data?.journal ?? [];
  return (
    <details
      className="alert-folder"
      open={!!(items.length || journal.length) || undefined}
    >
      <summary>
        {folder.label}{" "}
        <span>{items.length ? `${items.length} · наблюдения` : ""}</span>
      </summary>
      <ResourceNotice resource={resource} onRetry={onRefresh} />
      {resource.data && !items.length && (
        <p>Текущих задержек по доступным наблюдениям нет.</p>
      )}
      {items.length > 0 && (
        <ul className="alert-items">
          {items.map((item) => (
            <li key={item.id}>
              <strong>{states[item.state]}</strong>
              <p>{reasons[item.reason]}</p>
              <dl className="alert-fields">
                <div>
                  <dt>Устройство</dt>
                  <dd>
                    {item.device_name ?? item.device_id ?? "Не определено"}
                  </dd>
                </div>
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
            </li>
          ))}
        </ul>
      )}
      <PageLink
        className="text-link"
        to={`/folders/${encodeURIComponent(folder.id)}`}
      >
        Состояние папки и уведомления →
      </PageLink>
      {journal.length > 0 && (
        <details className="alert-journal">
          <summary>Журнал уведомлений</summary>
          <ul className="alert-items">
            {journal.map((entry) => (
              <li key={entry.id}>
                {entry.kind === "delivery_recovered"
                  ? "Доставка восстановлена"
                  : "Обнаружена задержка"}
                <p>
                  {formatTime(entry.created_at)} UTC ·{" "}
                  {receiptStates[entry.state]}
                </p>
              </li>
            ))}
          </ul>
        </details>
      )}
    </details>
  );
}
