import type { DeliveryPolicy, DeliverySummary, DeliveryVersion, Session } from "../types";
import { formatTime } from "../ui";
import "./deadlines.css";

export const evidenceLabels: Record<DeliveryPolicy["required_evidence"], string> = {
  syncthing: "Наблюдение Syncthing",
  device_bytes: "Сверка байтов на устройстве",
};

const date = new Intl.DateTimeFormat("ru-RU", {
  year: "numeric", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", timeZoneName: "short",
});

export function DeadlineTime({ iso }: { iso: string }) {
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return <>Время неизвестно</>;
  return <time dateTime={iso} title={formatTime(iso, "medium")}>{date.format(ms)}</time>;
}

const outcomes = {
  pending: "Срок ещё не наступил",
  met: "Подтверждено вовремя",
  missed: "Первоначальный срок пропущен",
  unknown: "Исходный результат неизвестен",
};

const percent = new Intl.NumberFormat("ru-RU", {
  style: "percent", maximumFractionDigits: 1,
});

export function DeadlineSummary({ summary, server }: { summary?: DeliverySummary; server?: boolean }) {
  // A center predating the revision log cannot report these figures.
  if (!summary) return null;
  const { due, met, missed, unknown, on_time_ratio: ratio } = summary;
  const valid = [due, met, missed, unknown].every((n) => Number.isSafeInteger(n) && n >= 0)
    && due === met + missed + unknown && (due ? ratio === met / due : ratio === null);
  const scope = server ? "Версии на сервере" : "Вся папка, включая архив";
  return (
    <section className="deadline-summary" aria-label="Сводка по первоначальным срокам">
      <div>
        <strong>Первоначальные сроки</strong>
        <small>{scope}</small>
      </div>
      {!valid ? <span>Не удалось проверить сводку.</span> : ratio === null ?
        <span>Пока нет заданий с наступившим сроком.</span> : (
        <>
          <div className="deadline-score">
            <strong>Вовремя · {met} из {due}</strong>
            <div className="deadline-bar" aria-hidden="true">
              <i style={{ flexGrow: met }} /><i style={{ flexGrow: missed }} /><i style={{ flexGrow: unknown }} />
            </div>
          </div>
          <div className="deadline-counts">
            <strong>{ratio < 1 && ratio > 0.999 ? "> 99,9 %" : percent.format(ratio)}</strong>
            <small>Пропущено · {missed} / Нет данных · {unknown}</small>
          </div>
        </>
      )}
    </section>
  );
}

export function DeadlineHistory({ version, names, user }: {
  version: DeliveryVersion;
  names: Map<string, string>;
  user?: Session["user"];
}) {
  const result = version.original_result;
  const revisions = version.policy_revisions ?? [];
  const first = revisions.find((item) => item.revision === result?.revision);
  const valid = result && first && first.deadline_at === result.deadline_at && Number.isFinite(Date.parse(result.deadline_at)) &&
    first.required_device_ids.length > 0 && (first.origin !== "legacy" || result.status === "unknown") &&
    Object.hasOwn(outcomes, result.status);
  const currentMiss = version.deadline_missed && (!valid || result.status !== "missed"
    || result.revision !== revisions.at(-1)?.revision);
  return (
    <>
      {currentMiss && <p className="delivery-warning" role="status">
        {result ? "Текущий срок пропущен." : "Срок пропущен."}
      </p>}
      {version.history_complete === false &&
        <p className="delivery-warning">История неполная. Изменения до обновления неизвестны.</p>}
      {result && <div className="deadline-outcome" data-status={valid ? result.status : "unknown"}>
        <strong>{valid ? outcomes[result.status] : outcomes.unknown}</strong>
        <span><DeadlineTime iso={result.deadline_at} /> · Условия №{result.revision}</span>
      </div>}
      {revisions.length > 0 && (
        <details className="deadline-log">
          <summary>История условий · {revisions.length}</summary>
          <ol>
            {revisions.slice().reverse().map((entry) => (
              <li key={entry.revision}>
                <strong>№{entry.revision} · {entry.origin === "legacy" ? "До обновления"
                  : entry.origin === "rule" ? "Правило папки №" + entry.rule_revision : "Вручную"}</strong>
                {entry.recorded_at && <span><DeadlineTime iso={entry.recorded_at} /></span>}
                {entry.author_id && <span>Автор · {entry.author_id === user?.id ? user.login + " (вы)" : entry.author_id}</span>}
                <span>{entry.deadline_at ? <>Срок · <DeadlineTime iso={entry.deadline_at} /></> : "Без срока"}</span>
                <span>{evidenceLabels[entry.required_evidence]}</span>
                <span>Обязательные устройства · {entry.required_device_ids.map((id) => names.get(id) ?? id).join(", ") || "не выбраны"}</span>
              </li>
            ))}
          </ol>
        </details>
      )}
    </>
  );
}
