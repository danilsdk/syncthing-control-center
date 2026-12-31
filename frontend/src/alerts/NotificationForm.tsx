import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
} from "react";
import type { ApiProvider } from "../provider";
import type { NotificationReceipt, NotificationSettings } from "../types";
import {
  ErrorNotice,
  ResourceNotice,
  useResource,
  type OnFailure,
} from "../ui";
import { receiptStates } from "./DeliveryAlerts";

interface NotificationProps {
  folderId: string;
  provider: ApiProvider;
  onFailure: OnFailure;
}

export function NotificationForm({
  deferred = false,
  ...props
}: NotificationProps & { deferred?: boolean }) {
  const [open, setOpen] = useState(false);
  if (deferred)
    return (
      <details
        className="panel alert-panel"
        onToggle={(event) => setOpen(event.currentTarget.open)}
      >
        <summary>Уведомления о доставке</summary>
        {open && <LoadSettings {...props} desktop />}
      </details>
    );
  return (
    <section className="panel alert-panel">
      <h2>Уведомления о доставке</h2>
      <LoadSettings {...props} />
    </section>
  );
}

function LoadSettings({
  folderId,
  provider,
  onFailure,
  desktop,
}: NotificationProps & { desktop?: boolean }) {
  const [revision, setRevision] = useState(0);
  const load = useCallback(
    async (signal: AbortSignal) => {
      const settings = await provider.notificationSettings(folderId, signal);
      const local = desktop
        ? await provider.desktopAlerts(folderId, signal)
        : undefined;
      return { settings, local };
    },
    [desktop, folderId, provider],
  );
  const resource = useResource(load, revision, onFailure);
  return (
    <>
      <ResourceNotice
        resource={resource}
        onRetry={() => setRevision(revision + 1)}
      />
      {resource.data && (
        <SettingsFields
          initial={resource.data.settings}
          desktop={resource.data.local}
          folderId={folderId}
          provider={provider}
          onFailure={onFailure}
        />
      )}
    </>
  );
}

function SettingsFields({
  initial,
  desktop,
  folderId,
  provider,
  onFailure,
}: {
  initial: NotificationSettings;
  desktop?: { available: boolean; enabled: boolean };
  folderId: string;
  provider: ApiProvider;
  onFailure: OnFailure;
}) {
  const [saved, setSaved] = useState(initial);
  const [enabled, setEnabled] = useState(initial.enabled);
  const [local, setLocal] = useState(initial.enabled && desktop?.enabled === true);
  const [savedLocal, setSavedLocal] = useState(desktop?.enabled === true);
  const [seconds, setSeconds] = useState(String(initial.delay_seconds));
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [receipt, setReceipt] = useState<NotificationReceipt>();
  const testId = useRef<string>(undefined);
  const value = Number(seconds);
  const edited =
    enabled !== saved.enabled ||
    value !== saved.delay_seconds ||
    local !== savedLocal;

  useEffect(() => {
    if (receipt?.state !== "pending") return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void provider
        .notificationReceipt(folderId, receipt.id, controller.signal)
        .then(setReceipt, (reason) => {
          if (controller.signal.aborted) return;
          onFailure(reason);
          setError(
            reason instanceof Error
              ? reason.message
              : "Не удалось обновить статус.",
          );
          setReceipt(undefined);
        });
    }, 5000);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [folderId, onFailure, provider, receipt]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const current = await provider.saveNotificationSettings(folderId, {
        enabled,
        delay_seconds: value,
      });
      setSaved(current);
      if (desktop?.available && savedLocal !== local) {
        setMessage("Подписка сохранена. Проверяем настройки этого компьютера…");
        const answer = await provider.saveDesktopAlerts(folderId, local).catch((reason) => {
          setMessage("Подписка сохранена. Изменение системных оповещений не подтверждено.");
          throw reason;
        });
        if (answer.enabled !== local)
          throw new Error("Проверьте разрешение на оповещения в системе.");
        setSavedLocal(answer.enabled);
      }
      setMessage("Настройки сохранены.");
    } catch (reason) {
      onFailure(reason);
      setError(
        reason instanceof Error
          ? reason.message
          : "Не удалось сохранить настройки.",
      );
    } finally {
      setBusy(false);
    }
  }

  async function sendTest() {
    setBusy(true);
    setError("");
    setMessage("");
    const id = (testId.current ??= crypto.randomUUID());
    try {
      setReceipt(await provider.testNotification(folderId, id));
      testId.current = undefined;
    } catch (reason) {
      onFailure(reason);
      setError(
        reason instanceof Error
          ? reason.message
          : "Не удалось поставить тест в очередь.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="form-stack alert-settings" onSubmit={submit}>
      <label className="alert-toggle">
        <input
          type="checkbox"
          checked={enabled}
          onChange={(event) => {
            setEnabled(event.target.checked);
            if (!event.target.checked) setLocal(false);
          }}
          disabled={busy}
        />
        Подписаться на уведомления
      </label>
      {desktop?.available && (
        <label className="alert-toggle">
          <input
            type="checkbox"
            checked={enabled && local}
            disabled={busy || !enabled}
            onChange={(event) => setLocal(event.target.checked)}
          />
          Показывать на этом компьютере, даже если окно SCC закрыто
        </label>
      )}
      <p>
        Записи о задержках и восстановлении доступны на обзоре в журнале этой
        папки.
      </p>
      <label>
        Порог задержки, секунды
        <input
          type="number"
          min={60}
          max={86400}
          step={1}
          required
          value={seconds}
          onChange={(event) => setSeconds(event.target.value)}
          disabled={busy}
        />
      </label>
      <div className="alert-actions">
        <button className="btn primary" disabled={busy || !edited}>
          Сохранить
        </button>
        {(!desktop?.available || local) && (
          <button
            className="btn"
            type="button"
            disabled={
              busy || edited || !saved.enabled || receipt?.state === "pending"
            }
            onClick={() => void sendTest()}
          >
            Поставить тест в очередь
          </button>
        )}
      </div>
      {message && <p role="status">{message}</p>}
      {receipt && (
        <p role="status">
          Тестовое уведомление · {receiptStates[receipt.state]}
        </p>
      )}
      {error && <ErrorNotice message={error} />}
    </form>
  );
}
