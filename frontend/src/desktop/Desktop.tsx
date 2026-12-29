import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { bindPreferences, folderName, saveSettings, useSettings, type Settings } from "../identity";
import { ApiProvider } from "../provider";
import type { ContentCheck, Folder, Node, Provider } from "../types";
import { formatTime, useResource, type OnFailure, type Resource } from "../ui";
import { navigate, PageLink } from "../navigation";
import "./desktop.css";

export function DesktopPreferences({ provider, children }: { provider: Provider; children: ReactNode }) {
  const desktop = provider instanceof ApiProvider && provider.desktop;
  const [ready, setReady] = useState(!desktop);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    if (!desktop) return;
    const controller = new AbortController();
    const signal = controller.signal;
    let detach: (() => void) | undefined;
    let queue = Promise.resolve();
    const media = window.matchMedia("(prefers-color-scheme: light)");
    let theme: Settings["theme"] = "system";
    const paint = () => {
      document.documentElement.dataset.desktopTheme =
        theme === "system" ? (media.matches ? "light" : "dark") : theme;
    };
    media.addEventListener("change", paint);
    async function init(api: ApiProvider) {
      let initial: Settings = {};
      let loaded = false;
      try {
        initial = await api.desktopPreferences(signal);
        if (!initial || typeof initial !== "object" || Array.isArray(initial)) throw Error();
        loaded = true;
      } catch {
        if (signal.aborted) return;
        initial = {};
        setProblem("Не удалось прочитать настройки. Изменения действуют до выхода из аккаунта.");
      }
      if (signal.aborted) return;
      theme = initial.theme ?? "system";
      paint();
      detach = bindPreferences(initial, value => {
        theme = value.theme ?? "system";
        paint();
        if (!loaded) return;
        queue = queue.then(async () => {
          if (signal.aborted) return;
          try {
            await api.desktopPreferences(signal, value);
            if (!signal.aborted) setProblem("");
          } catch {
            if (!signal.aborted) setProblem("Не удалось подтвердить сохранение настроек.");
          }
        });
      });
      setReady(true);
    }
    void init(provider);
    return () => {
      controller.abort();
      detach?.();
      media.removeEventListener("change", paint);
      delete document.documentElement.dataset.desktopTheme;
    };
  }, [desktop, provider]);
  return <>
    {problem && <p className="desktop-warning" role="status">{problem}</p>}
    {ready ? children : <p className="desktop-warning" role="status">Открываем профиль…</p>}
  </>;
}

export function DesktopSettings({ logout, busy }: { logout: () => void; busy: boolean }) {
  const settings = useSettings();
  const dialog = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const toMaintenance = () => {
    dialog.current?.close();
    const panel = document.querySelector<HTMLDetailsElement>("details.maintenance");
    if (panel) {
      panel.open = true;
      requestAnimationFrame(() => panel.querySelector("summary")?.focus());
    } else {
      sessionStorage.setItem("scc-return-maintenance", "1");
      navigate("/overview");
    }
  };
  return <>
    <button className="btn" type="button" ref={trigger} aria-haspopup="dialog"
      onClick={() => dialog.current?.showModal()}>Настройки</button>
    <dialog className="desktop-settings" ref={dialog} aria-labelledby="desktop-title"
      onClose={() => trigger.current?.focus()}>
      <header><h2 id="desktop-title">Настройки SCC</h2>
        <button className="btn" type="button" onClick={() => dialog.current?.close()}>Закрыть</button>
      </header>
      <label>Оформление
        <select value={settings.theme ?? "system"} onChange={event => {
          saveSettings({ ...settings, theme: event.target.value as Settings["theme"] });
        }}>
          <option value="system">Как в системе</option>
          <option value="light">Светлое</option>
          <option value="dark">Тёмное</option>
        </select>
      </label>
      <h3>Локальный центр</h3>
      <button className="btn" type="button" onClick={toMaintenance}>Обслуживание и диагностика</button>
      <a className="text-link" href="/setup/">Открыть мастер центра</a>
      <p>В мастере можно подключить компьютер, восстановить данные или остановить SCC.
        При остановке расписания перестают выполняться.</p>
      <button className="btn" type="button" disabled={busy} onClick={() => {
        dialog.current?.close();
        logout();
      }}>Выйти из аккаунта</button>
      <p>Центр и расписания продолжат работать в фоне.</p>
    </dialog>
  </>;
}

function useVerification(checks: ContentCheck[], stale: boolean) {
  const last = checks.filter(c => Number.isFinite(Date.parse(c.checked_at)))
    .sort((a, b) => Date.parse(b.checked_at) - Date.parse(a.checked_at))[0];
  // A positive result can expire between successive 30-second refreshes.
  const [, refresh] = useState(0);
  const expiry = last && Math.min(Date.parse(last.checked_at),
    last.verified_at && last.result === "match" ? Date.parse(last.verified_at) : Infinity) + 45_000;
  useEffect(() => {
    if (!expiry) return;
    const remaining = expiry - Date.now();
    if (remaining > 0 && remaining <= 45_000) {
      const timer = setTimeout(() => refresh(n => n + 1), remaining + 1);
      return () => clearTimeout(timer);
    }
  }, [expiry]);
  if (!last) return "Ещё нет сверки";
  const delta = Date.now() - Date.parse(last.checked_at);
  const verified = last.verified_at ? Date.now() - Date.parse(last.verified_at) : NaN;
  const status = stale || !last.current || delta < 0 || delta >= 45_000 ? "Устарела" :
    last.result === "mismatch" ? "Различие" :
      last.result !== "match" || !(verified >= 0 && verified < 45_000) ? "Без подтверждения" : "Совпадение";
  return status + " · " + formatTime(last.checked_at, "medium");
}

export function DesktopOverview({ provider, nodes, folders, revision, onFailure }: {
  provider: ApiProvider; nodes: Resource<Node[]>; folders: Folder[]; revision: number; onFailure: OnFailure;
}) {
  const settings = useSettings();
  const folder = folders.find(item => item.present && item.id === settings.featured) ??
    folders.find(item => item.present);
  const folderId = folder?.id;
  const service = useResource(useCallback((signal: AbortSignal) =>
    provider.maintenance(signal), [provider]), revision, onFailure, true);
  const copy = useResource(useCallback(async (signal: AbortSignal) => {
    if (!folderId) return { folderId, checks: [] };
    const mode = await provider.storageMode(folderId, signal);
    const history = await provider.deliveryHistory(folderId, 0, signal, mode.mode === "device_only");
    const checks = history.items.filter(v => !v.ended_at).flatMap(v =>
      v.recipients.flatMap(recipient => recipient.content_check ? [{
        ...recipient.content_check, current: recipient.content_check.current &&
          recipient.state !== "offline" && recipient.state !== "stale",
      }] : []));
    return { folderId, checks };
  }, [folderId, provider]), revision, onFailure, true);
  const active = nodes.data?.filter(n => n.enabled) ?? [];
  const online = active.filter(n => n.api_status === "ok" && !n.is_stale && n.last_checked_at);
  const running = service.data?.database_ready && service.data.worker_alive && service.data.alerts_alive;
  const centerState = service.loading ? "Проверяем" : service.error || !service.data ? "Нет данных" :
    running ? "Службы работают" : "Нужна проверка";
  const network = nodes.error || !nodes.data ? "Нет данных" : active.length === 0 ?
    "Нет активных устройств" : online.length + " из " + active.length + " на связи";
  const latest = useVerification(copy.data?.checks ?? [],
    !!folder && (folder.is_stale || !online.some(node => node.id === folder.node_id)));
  const verified = !folder ? "Нет выбранной папки" : copy.loading ? "Проверяем" :
    copy.error || copy.data?.folderId !== folderId || !copy.data ? "Нет данных" : latest;
  return <section className="desktop-overview" aria-label="Сводка приложения">
    <dl>
      <div><dt>Центр</dt><dd>{centerState}</dd></div>
      <div><dt>Устройства</dt><dd>{network}</dd></div>
      <div><dt>Последняя сверка{folder && " · " + folderName(folder, settings)}</dt><dd>{verified}</dd></div>
    </dl>
    {!service.loading && (service.error || !running) ?
      <p>Проверьте службы в разделе «Состояние центра».</p> :
      nodes.error || online.length < active.length ?
        <p><PageLink to="/devices">Проверить связь с устройствами</PageLink></p> :
        folder && <p><PageLink to={"/folders/" + encodeURIComponent(folder.id)}>Открыть папку</PageLink>
          {" · "}Сверка одной версии не подтверждает доставку остальных файлов.</p>}
  </section>;
}
