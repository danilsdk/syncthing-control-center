import { useCallback, useState, type FormEvent } from "react";
import { ApiProvider, isProviderError } from "../provider";
import type { Folder, FolderPermissions, ObserverReview } from "../types";
import {
  ErrorNotice,
  ResourceNotice,
  useResource,
  type OnFailure,
} from "../ui";
import "./observer.css";

interface Props {
  folder: Folder;
  device?: string;
  provider: ApiProvider;
  onFailure: OnFailure;
}

export function ObserverAccess(props: Props) {
  const [open, setOpen] = useState(false);
  return (
    <details
      className="panel alert-panel observer-access"
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary>Доступ наблюдателей</summary>
      {open && <Observers {...props} />}
    </details>
  );
}

function rights(p: FolderPermissions) {
  return [
    p.view_status && "состояние",
    p.read_files && "чтение файлов",
    p.upload_files && "загрузка файлов",
    p.manage_folder && "управление",
  ]
    .filter(Boolean)
    .join(", ");
}

type Action = "allow" | "revoke" | "disable";

function Observers({ folder, device, provider, onFailure }: Props) {
  const [selected, select] = useState("");
  const [revision, refresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [confirm, setConfirm] = useState(false);
  const load = useCallback(
    async (signal: AbortSignal) => {
      const accounts = await provider.listObservers(signal);
      const review = selected
        ? await provider.observerReview(selected, signal)
        : undefined;
      return { accounts, review, revision };
    },
    [provider, selected, revision],
  );
  const result = useResource(load, revision, onFailure);
  // Never apply the previous selection while the new review is in flight.
  const data = result.data?.revision === revision ? result.data : undefined;
  const review =
    data?.review?.account.id === selected ? data.review : undefined;
  const account = review?.account;
  const viewed = review?.assignments.find((a) => a.folder_id === folder.id)
    ?.permissions.view_status;

  function reset(id: string) {
    setError("");
    setMessage("");
    setConfirm(false);
    select(id);
    refresh((value) => value + 1);
  }

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = event.currentTarget;
    const fields = new FormData(form);
    const login = String(fields.get("login")).trim().toLowerCase();
    form.reset();
    setBusy(true);
    setError("");
    setMessage("");
    try {
      let id: string | undefined;
      try {
        id = (
          await provider.createObserver(login, String(fields.get("password")))
        ).id;
      } catch (reason) {
        if (!isProviderError(reason) || reason.status === 401) throw reason;
        if (reason.status === 409) {
          reset("");
          setError(
            "Логин занят. Выберите существующего наблюдателя или другой логин.",
          );
          return;
        }
        if (reason.status >= 400 && reason.status < 500) throw reason;
      }
      const accounts = await provider.listObservers();
      const found = accounts.find((item) => item.login === login);
      if (!found || (id && found.id !== id)) throw new Error();
      reset(found.id);
      if (id && !found.is_active)
        setMessage(
          "Учётная запись создана. Вход пока закрыт, права не выданы.",
        );
      else
        setMessage(
          "Учётная запись найдена. Проверьте логин и права перед выдачей доступа.",
        );
    } catch (reason) {
      onFailure(reason);
      reset("");
      setError(
        "Создание не подтверждено. Проверьте список перед новой попыткой.",
      );
    } finally {
      fields.delete("password");
      setBusy(false);
    }
  }

  async function change(before: ObserverReview, action: Action) {
    if (busy) return;
    setBusy(true);
    setMessage("");
    setError("");
    setConfirm(false);
    try {
      let rejected = false;
      try {
        await provider.changeObserver(folder.id, before, action);
      } catch (reason) {
        if (isProviderError(reason) && reason.status === 401) throw reason;
        rejected =
          isProviderError(reason) &&
          reason.status >= 400 &&
          reason.status < 500;
      }
      // A lost response can follow a committed change. Only read the current state.
      const current = await provider.observerReview(before.account.id);
      const hasView = current.assignments.some(
        (a) => a.folder_id === folder.id && a.permissions.view_status,
      );
      if (
        rejected ||
        current.account.login !== before.account.login ||
        (action === "disable"
          ? current.account.is_active
          : action === "allow"
            ? !current.account.is_active || !hasView
            : hasView)
      ) {
        throw new Error();
      }
      setMessage(
        action === "disable"
          ? "Вход отключён для всех папок."
          : action === "allow"
            ? "Вход разрешён. Просмотр этой копии подтверждён."
            : "Просмотр этой копии отозван.",
      );
    } catch (reason) {
      onFailure(reason);
      setError(
        "Изменение не подтверждено. Сверьте актуальные права перед повтором.",
      );
    } finally {
      refresh((value) => value + 1);
      setBusy(false);
    }
  }

  return (
    <div className="observer-body">
      <div>
        <h3>
          {folder.label} · {device ?? "Устройство не определено"}
        </h3>
        <p>
          Наблюдатель входит в панель на этом компьютере. Ему доступны состояние
          этой копии, причины задержек и свой журнал уведомлений.
        </p>
        <p>
          Просмотр не даёт прав на файлы, управление и приглашения. Состав
          обмена не изменится.
        </p>
      </div>
      <ResourceNotice resource={result} onRetry={() => reset(selected)} />
      {data && (
        <label>
          Наблюдатель
          <select
            value={selected}
            disabled={busy}
            onChange={(e) => reset(e.target.value)}
          >
            <option value="">Новая учётная запись</option>
            {data.accounts.map((item) => (
              <option key={item.id} value={item.id}>
                {item.login} ·{" "}
                {item.is_active ? "вход разрешён" : "вход закрыт"}
              </option>
            ))}
          </select>
        </label>
      )}
      {data && !selected && (
        <form className="observer-create" onSubmit={create}>
          <label>
            Логин наблюдателя
            <input
              name="login"
              autoComplete="off"
              disabled={busy}
              required
              maxLength={64}
              pattern="[a-zA-Z0-9._\-]+"
              title="Латинские буквы, цифры, точка, дефис или подчёркивание"
            />
          </label>
          <label>
            Пароль наблюдателя
            <input
              type="password"
              name="password"
              autoComplete="new-password"
              disabled={busy}
              minLength={15}
              maxLength={1024}
              required
              placeholder="От 15 символов"
            />
          </label>
          <div className="alert-actions">
            <button type="submit" className="btn primary" disabled={busy}>
              Создать учётную запись
            </button>
          </div>
          <small>После создания отдельно разрешите вход и просмотр.</small>
        </form>
      )}
      {review && account && (
        <>
          <div>
            <strong>
              {account.login} ·{" "}
              {account.is_active ? "Вход разрешён" : "Вход закрыт"}
            </strong>
            <p>
              {viewed
                ? "Просмотр этой копии назначен."
                : "Просмотр этой копии не назначен."}
            </p>
            {review.assignments.length > 0 && (
              <>
                <p>
                  {account.is_active
                    ? "Все назначенные права"
                    : "При включении входа станут доступны и прежние права"}
                </p>
                <ul className="alert-items">
                  {review.assignments.map((a) => (
                    <li key={a.folder_id}>
                      {a.label} · {a.device} — {rights(a.permissions)}
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>
          <div className="alert-actions">
            {(!account.is_active || !viewed) && folder.present && device && (
              <button
                type="button"
                className="btn primary"
                disabled={busy}
                onClick={() => void change(review, "allow")}
              >
                {account.is_active
                  ? "Разрешить просмотр"
                  : "Разрешить вход и просмотр"}
              </button>
            )}
            {viewed && (
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() => void change(review, "revoke")}
              >
                Отозвать просмотр
              </button>
            )}
            {account.is_active && !confirm && (
              <button
                type="button"
                className="quiet"
                disabled={busy}
                onClick={() => setConfirm(true)}
              >
                Отключить вход
              </button>
            )}
          </div>
          {confirm && account.is_active && (
            <div>
              <p>
                Закрыть вход для {account.login} во все папки? Назначенные права
                сохранятся.
              </p>
              <div className="alert-actions">
                <button
                  type="button"
                  className="btn"
                  onClick={() => void change(review, "disable")}
                >
                  Да, отключить вход
                </button>
                <button
                  type="button"
                  className="quiet"
                  onClick={() => setConfirm(false)}
                >
                  Отмена
                </button>
              </div>
            </div>
          )}
        </>
      )}
      {busy && <p role="status">Проверяем права…</p>}
      {message && <p role="status">{message}</p>}
      {error && <ErrorNotice message={error} />}
    </div>
  );
}
