import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { Folder, Node, Rule, Provider, Execution, ManualPause } from "./types";
import {
  Badge,
  ErrorNotice,
  formatTime,
  ResourceNotice,
  useResource,
  StateCard,
  type OnFailure,
} from "./ui";
import {
  BackToFolders,
  PageLink,
  useQueryUpdate,
  useRoute,
  navigate,
} from "./navigation";
import {
  folderName,
  folderPath,
  observation,
  isFresh,
  FolderIcon,
  choices,
  useSettings,
  saveAppearance,
  rulePath,
  attemptPath,
  type Appearance,
} from "./identity";
import { Icon } from "./icons";
import { ApiProvider, canPauseFolder } from "./provider";
import { NextWindows } from "./planner";
import { FolderStorage } from "./storage/FolderStorage";
import { desired, dayNames } from "./overview";
import { FolderMap, copyHistory } from "./topology";
import { ManualScheduleActions, OverrideStatus } from "./manual/pause";

export type WorkspaceData = {
  folders: Folder[];
  fileFolderId?: string;
  nodes: Node[];
  rules?: Rule[];
  ready: boolean;
  provider: Provider;
  onRefresh: () => void;
  onFailure: OnFailure;
  revision: number;
};
export function FolderCatalog({ folders, nodes, ready }: WorkspaceData) {
  const prefs = useSettings(),
    { query } = useRoute(),
    update = useQueryUpdate();
  const search = query.get("search") ?? "",
    node = query.get("node") ?? "",
    state = query.get("state") ?? "";
  const input = useRef<HTMLInputElement>(null),
    restored = useRef(false);
  useEffect(() => {
    const fn = (e: KeyboardEvent) => {
      if (
        e.key === "/" &&
        !e.ctrlKey &&
        !e.metaKey &&
        !(
          e.target instanceof HTMLElement &&
          e.target.closest("input,select,textarea,[contenteditable]")
        )
      ) {
        e.preventDefault();
        input.current?.focus();
      }
    };
    window.addEventListener("keydown", fn);
    return () => window.removeEventListener("keydown", fn);
  }, []);
  useEffect(() => {
    if (!ready || restored.current) return;
    const pos = history.state?.list;
    if (!pos) return;
    const frame = requestAnimationFrame(() => {
      restored.current = true;
      if (pos.focus)
        document
          .querySelector<HTMLElement>(
            '[data-focus="' + CSS.escape(pos.focus) + '"]',
          )
          ?.focus({ preventScroll: true });
      window.scrollTo(0, pos.y);
    });
    return () => cancelAnimationFrame(frame);
  }, [ready]);
  const presentFolders = folders.filter((f) => f.present);
  const nodeIdsWithFolders = new Set(presentFolders.map((f) => f.node_id));
  const catalogNodes = nodes.filter((n) => nodeIdsWithFolders.has(n.id));
  const groups = catalogNodes
    .filter((n) => !node || n.id === node)
    .map((n) => ({
      n,
      items: presentFolders.filter(
        (f) =>
          f.node_id === n.id &&
          (!state || (state === "fresh") === isFresh(f, n)) &&
          [
            folderName(f, prefs),
            f.label,
            f.syncthing_folder_id,
            n.display_name,
            n.syncthing_device_id,
          ]
            .join(" ")
            .toLocaleLowerCase()
            .includes(search.toLocaleLowerCase().trim()),
      ),
    }))
    .filter((g) => g.items.length);
  return (
    <>
      <div className="catalog-tools">
        <label className="searchbox">
          <Icon name="search" />
          <span className="only-reader">Найти папку</span>
          <input
            type="search"
            ref={input}
            placeholder="Имя папки, ID или узел"
            value={search}
            onChange={(e) => update({ search: e.target.value })}
          />
          <kbd aria-hidden="true">/</kbd>
        </label>
        <label>
          Узел
          <select
            value={node}
            onChange={(e) => update({ node: e.target.value })}
          >
            <option value="">Все узлы</option>
            {catalogNodes.map((n) => (
              <option key={n.id} value={n.id}>
                {n.display_name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Наблюдение
          <select
            value={state}
            onChange={(e) => update({ state: e.target.value })}
          >
            <option value="">Все состояния</option>
            <option value="stale">Без свежих данных</option>
            <option value="fresh">Свежие данные</option>
          </select>
        </label>
      </div>
      <div id="inventory">
        {groups.map(({ n, items }) => (
          <section key={n.id} className="catalog-group">
            <header>
              <h2>
                <Icon name="server" /> {n.display_name}
              </h2>
              <span className="mono">{items.length}</span>
            </header>
            <div className="catalog-head">
              <span>Папка</span>
              <span>Наблюдение</span>
              <span>По расписанию сейчас</span>
              <span />
            </div>
            {items.map((f) => (
              <div className="catalog-row" key={f.id}>
                <PageLink
                  to={folderPath(f)}
                  focusKey={f.id}
                  className="identity-link"
                >
                  <FolderIcon value={prefs.folders?.[f.id]} />
                  <span className="catalog-name">
                    <strong>{folderName(f, prefs)}</strong>
                    <small>{f.syncthing_folder_id}</small>
                  </span>
                </PageLink>
                <span data-fresh="">
                  <Badge
                    value={isFresh(f, n) ? "ok" : "unknown"}
                    label={observation(f, n)}
                  />
                </span>
                <span className="catalog-desired">
                  {f.active_rule_id ? desired(f.desired_paused) : "Без правила"}
                </span>
                <PageLink
                  className="iconbtn"
                  to={folderPath(f) + "/appearance"}
                  focusKey={f.id + "-appearance"}
                  data-tip="Имя и значок"
                  aria-label={"Имя и значок: " + folderName(f, prefs)}
                >
                  <Icon name="tune" />
                </PageLink>
              </div>
            ))}
          </section>
        ))}
      </div>
      {ready && !groups.length && (
        <StateCard
          title={
            presentFolders.length
              ? "Папок по этим условиям нет"
              : "Папок пока нет"
          }
        >
          {presentFolders.length > 0 && (
            <button
              className="text-link"
              onClick={() => update({ search: "", node: "", state: "" })}
            >
              Сбросить фильтры
            </button>
          )}
        </StateCard>
      )}
    </>
  );
}
export function FolderAppearance({ f }: { f: Folder }) {
  const prefs = useSettings(),
    [draft, setDraft] = useState<Appearance>(() => ({
      ...prefs.folders?.[f.id],
      label: folderName(f, prefs),
    })),
    [error, setError] = useState("");
  function leave() {
    if (
      history.state?.previous?.split("?")[0] === "/folders" ||
      history.state?.previous === folderPath(f)
    )
      history.back();
    else navigate(folderPath(f), { replace: true });
  }
  return (
    <>
      <BackToFolders />
      <div className="custom-layout">
        <form
          className="panel editor"
          onSubmit={(e) => {
            e.preventDefault();
            const label = draft.label?.trim(),
              symbol = draft.symbol?.trim();
            if (!label) return setError("Введите название.");
            if (
              symbol &&
              [
                ...new Intl.Segmenter("ru", {
                  granularity: "grapheme",
                }).segment(symbol),
              ].length !== 1
            )
              return setError("Введите один символ или эмодзи.");
            try {
              saveAppearance(f.id, { ...draft, label, symbol });
              leave();
            } catch {
              setError("Не удалось сохранить оформление папки.");
            }
          }}
        >
          <h2>Имя и значок</h2>
          <p className="hint">
            Оформление меняется только в этой панели. Folder ID —{" "}
            {f.syncthing_folder_id}.
          </p>
          <label>
            Название в панели
            <input
              required
              maxLength={64}
              value={draft.label ?? ""}
              onChange={(e) => setDraft({ ...draft, label: e.target.value })}
            />
          </label>
          <fieldset>
            <legend>Значок</legend>
            <div className="glyph-picker">
              {(Object.keys(choices) as (keyof typeof choices)[]).map((k) => (
                <label key={k} data-tip={choices[k]}>
                  <input
                    type="radio"
                    name="glyph"
                    aria-label={choices[k]}
                    checked={!draft.symbol && (draft.glyph ?? "folder") === k}
                    onChange={() =>
                      setDraft({ ...draft, glyph: k, symbol: "" })
                    }
                  />
                  <span>
                    <Icon name={k} />
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
          <label>
            Свой символ или эмодзи
            <input
              value={draft.symbol ?? ""}
              maxLength={32}
              onChange={(e) => setDraft({ ...draft, symbol: e.target.value })}
              placeholder="Например, 📚"
            />
          </label>
          {error && <p role="alert">{error}</p>}
          <div className="actions">
            <button className="btn primary">Сохранить оформление</button>
            <button className="quiet" type="button" onClick={leave}>
              Отмена
            </button>
          </div>
        </form>
        <aside className="identity-preview">
          <span className="panel-label">Предпросмотр</span>
          <div className="identity-link">
            <FolderIcon value={draft} />
            <div>
              <strong>{draft.label || f.label}</strong>
              <small>{f.syncthing_folder_id}</small>
            </div>
          </div>
        </aside>
      </div>
    </>
  );
}
function PauseConsent({ provider, folder, agent, permitted, refresh, revision }: {
  provider: ApiProvider; folder: string; agent: string; permitted: boolean;
  refresh: () => void; revision: number;
}) {
  const [permission, setPermission] = useState<Awaited<ReturnType<ApiProvider["pausePermission"]>>>();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const state = permission?.status;
  const waiting = state === "waiting" || state === "confirming";
  const granted = state === "granted";
  useEffect(() => {
    if (busy) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const status = await provider.pausePermission("status", folder, agent, undefined, controller.signal);
        if (controller.signal.aborted) return;
        setPermission(status);
        setFailed(false);
        if ((status.status === "granted") !== permitted && status.status !== state) refresh();
        if (status.status === "waiting" || status.status === "confirming")
          timer = setTimeout(read, 2500);
      } catch {
        if (!controller.signal.aborted && waiting) {
          setFailed(true);
          timer = setTimeout(read, 5000);
        }
      }
    }
    void read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [provider, folder, agent, busy, revision, state, waiting, permitted, refresh]);
  if (!permission || !state) return null;
  async function change() {
    setBusy(true);
    try {
      const updated = await provider.pausePermission(waiting || granted ? "stop" : "request",
        folder, agent, permission?.operation ?? undefined);
      setPermission(updated);
      setFailed(false);
      refresh();
    } catch { setFailed(true); }
    finally { setBusy(false); }
  }
  return (
    <div>
      <p className="hint" role="status">
        {failed ? "Проверьте связь с устройством и повторите запрос." :
          state === "waiting" ? "Откройте SCC на втором компьютере и разрешите управление паузой в течение пяти минут." :
          state === "confirming" ? "Ожидаем подтверждение от службы устройства." :
          granted ? "При отзыве состояние папки не изменится. Если обмен приостановлен, сначала возобновите его." :
          state === "declined" ? "Устройство отклонило запрос. Наблюдение сохранено." :
          state === "expired" ? "Время запроса истекло. Можно запросить разрешение снова." :
          state === "revoked" ? "Право на паузу отозвано. Наблюдение сохранено." :
          "Для расписаний требуется согласие на втором компьютере. Пауза затронет все связи этой папки."}
      </p>
      <button type="button" className="btn" disabled={busy} onClick={() => void change()}>
        {state === "waiting" ? "Отменить запрос" : granted || state === "confirming"
          ? "Отозвать право на паузу" : "Запросить управление паузой"}
      </button>
    </div>
  );
}

export function FolderDetail({
  f,
  fileFolderId,
  folders,
  nodes,
  revision,
  n,
  rules,
  provider,
  ready,
  onRefresh,
  onFailure,
}: { f: Folder; n?: Node } & WorkspaceData) {
  const prefs = useSettings(),
    r = rules?.find((x) => x.folder_id === f.id && x.enabled),
    related = r ?? rules?.find((x) => x.folder_id === f.id);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [attempt, setAttempt] = useState<Execution | null>(null),
    [poll, setPoll] = useState(0);
  const requestInFlight = useRef(false);
  const { node_id, id, syncthing_folder_id } = f;
  const manualState = useSyncExternalStore(
    useCallback((listener) => provider.subscribeManualRequests(listener), [provider]),
    useCallback(() => provider.manualRequestState(id), [provider, id]),
  );
  const commandDisabled = busy || manualState !== "idle" || attempt?.status === "pending";
  const loadTopology = useCallback(
    () => provider.getTopology({ node_id, id, syncthing_folder_id }),
    [provider, node_id, id, syncthing_folder_id],
  );
  const topology = useResource(loadTopology, revision, onFailure, true);
  const anchor = topology.data?.participants.find(
    (p) => p.relationship === "anchor",
  );
  // Registry results may still contain counters from before a failed probe.
  // A12 hides those counters and carries the current read error.
  const observed = anchor
    ? {
        ...f,
        present: anchor.present === true,
        actual_paused: anchor.actual_paused,
        config_observed_at: anchor.config_observed_at,
        is_stale: anchor.is_stale || anchor.api_status !== "ok",
      }
    : f;
  const fresh = isFresh(observed, n);
  const permitted = canPauseFolder(f, n);
  const canControl =
    ready && !!rules && fresh && permitted && isFresh(f, n) &&
    (n?.via_agent || (!topology.loading && anchor?.present === true));
  const canResume =
      canControl &&
      observed.actual_paused === true &&
      (n?.via_agent || anchor?.allowed_actions?.includes("resume")) &&
      !r &&
      !f.active_rule_id &&
      f.actual_paused === true;
  useEffect(() => {
    if (!attempt || attempt.status !== "pending") return;
    let live = true;
    const timer = setTimeout(async () => {
      try {
        const record = await provider.getExecution(attempt.id);
        if (
          record.id !== attempt.id ||
          record.node_id !== node_id ||
          record.folder_id !== id
        )
          throw new Error("Не удалось сверить попытку с выбранной копией.");
        if (live) {
          setAttempt(record);
          setError("");
          if (record.status !== "pending") onRefresh();
        }
      } catch (e) {
        if (live) {
          onFailure(e);
          setError(e instanceof Error ? e.message : "Проверка недоступна.");
        }
      }
    }, 1500);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [attempt, provider, onFailure, onRefresh, poll, node_id, id, revision]);
  async function runManual(
    action: () => Promise<Execution> | Promise<Rule>,
    retrying = false,
  ) {
    if ((!canControl && !retrying) || requestInFlight.current || attempt?.status === "pending") return;
    if (provider.manualRequestState(id) !== (retrying ? "unconfirmed" : "idle")) return;
    requestInFlight.current = true;
    setBusy(true);
    setError("");
    try {
      const a = await action();
      if ("status" in a) {
        if (a.node_id !== node_id || a.folder_id !== id)
          throw new Error("Ответ относится к другой копии папки.");
        setAttempt({ ...a, status: "pending", verified_at: null });
      } else {
        setAttempt(null);
      }
      onRefresh();
    } catch (e) {
      onFailure(e);
      setError(e instanceof Error ? e.message : "Запрос не подтверждён.");
    } finally {
      requestInFlight.current = false;
      setBusy(false);
    }
  }
  function submitManual(command: ManualPause) {
    return runManual(() => provider.requestManual(command));
  }
  return (
    <>
      <BackToFolders />
      <section className="dossier">
        <div className="dossier-identity">
          <FolderIcon value={prefs.folders?.[f.id]} />
          <div>
            <p className="panel-label">
              Папка · {n?.display_name ?? f.node_id}
            </p>
            <h1>{folderName(f, prefs)}</h1>
            <code>{f.syncthing_folder_id}</code>
          </div>
        </div>
        <div className="dossier-actions">
          {/* B10 also works without the topology route. Its target is an exact folder UUID. */}
          {f.present &&
            n?.enabled !== false &&
            f.id === fileFolderId &&
            !topology.loading &&
            (!anchor || (anchor.present && anchor.files_available)) && (
              <PageLink
                className="btn primary"
                to={"/files?folder_id=" + encodeURIComponent(f.id)}
              >
                <Icon name="docs" /> Открыть файлы
              </PageLink>
            )}
          <PageLink className="quiet" to={folderPath(f) + "/appearance"}>
            <Icon name="tune" />
            Имя и значок
          </PageLink>
          <button
            className="quiet"
            disabled={prefs.featured === f.id}
            onClick={() => {
              try {
                saveAppearance(f.id);
              } catch {
                setError("Не удалось закрепить папку на обзоре.");
              }
            }}
          >
            <Icon name="pin" />
            {prefs.featured === f.id ? "На обзоре" : "На обзор"}
          </button>
        </div>
      </section>
      {provider instanceof ApiProvider && (
        <FolderStorage key={f.id} folder={f} provider={provider} revision={revision} onFailure={onFailure}
          serverDeviceId={n?.syncthing_device_id} topology={topology.data}
          legacyAvailable={f.present && n?.enabled !== false} />
      )}
      <ResourceNotice resource={topology} onRetry={onRefresh} />
      {topology.data && (
        <FolderMap
          topology={topology.data}
          folders={folders}
          nodes={nodes}
          rules={rules}
        />
      )}
      <div className="dossier-grid">
        <section className="panel">
          <h2>Наблюдение · {n?.display_name ?? f.node_id}</h2>
          <Badge
            value={fresh ? "ok" : "unknown"}
            label={observation(observed, n)}
          />
          <dl className="facts">
            {[
              [
                "Фактическая пауза",
                observed.actual_paused === null
                  ? "Неизвестна"
                  : (observed.actual_paused ? "Включена" : "Выключена") +
                    (fresh ? "" : " · устарело"),
              ],
              ["Конфигурация", formatTime(observed.config_observed_at)],
              ["Синхронизация", anchor?.runtime_state ?? "Неизвестно"],
              ["Последнее чтение", formatTime(anchor?.runtime_observed_at)],
              ["Осталось байт", anchor?.need_bytes ?? "Неизвестно"],
              ["Ошибки получения", anchor?.pull_errors ?? "Неизвестно"],
            ].map(([k, v]) => (
              <div key={k}>
                <dt>{k}</dt>
                <dd>{v}</dd>
              </div>
            ))}
          </dl>
          {n?.via_agent && permitted && (
            <p className="hint">Команду выполнит локальная служба. Пауза затрагивает всю папку на этом компьютере.</p>
          )}
          {n?.via_agent && f.agent_access?.agent_id && provider instanceof ApiProvider &&
            provider.hasLocalSetup() && (
              <PauseConsent key={id + f.agent_access.agent_id} provider={provider} folder={id}
                agent={f.agent_access.agent_id} permitted={permitted} refresh={onRefresh} revision={revision} />
            )}
          {canResume ? (
            <button
              className="btn primary"
              disabled={commandDisabled}
              onClick={() => void runManual(() => provider.resume(f.id))}
            >
              Возобновить
            </button>
          ) : canControl && !r && !f.active_rule_id && observed.actual_paused === false ? (
            <button type="button" className="btn primary"
              disabled={commandDisabled}
              onClick={() => void submitManual({
                folder_id: id, mode: "set", desired_paused: true,
              })}>
              Поставить на паузу
            </button>
          ) : (
            <p className="hint">
              {!fresh
                ? "Для команды нужно свежее наблюдение."
                : !permitted
                  ? "Для этого узла доступно только наблюдение."
                  : r
                    ? "Действующее расписание показано в соседней панели."
                    : observed.actual_paused
                      ? "Возобновление сейчас недоступно."
                      : "Возобновление не требуется."}
            </p>
          )}
        </section>
        <section className="panel">
          <div className="panel-label">
            <Icon name="calendar" />
            Расписание
          </div>
          {related ? (
            <>
              <div className="large-time">
                {related.start_time.slice(0, 5)}
                <i>—</i>
                {related.end_time.slice(0, 5)}
              </div>
              <p>
                {dayNames(related.days_of_week)} · {related.timezone}
              </p>
              <p className="hint">
                {related.enabled
                  ? "По расписанию сейчас · " + desired(f.desired_paused)
                  : "Расписание выключено"}
              </p>
              <OverrideStatus rule={related} />
              {n?.via_agent && related.enabled && <>
                <h3>Ближайшие окна обмена</h3>
                <NextWindows rule={related} />
                <p className="hint">Вне окна вся папка будет на паузе, если не действует временное исключение.</p>
              </>}
              {permitted && r?.id === f.active_rule_id && r && (
                <ManualScheduleActions
                  key={r.id}
                  rule={r}
                  disabled={!canControl || commandDisabled}
                  submit={submitManual}
                  turnOff={() => runManual(() => provider.setRuleEnabled(r, false))}
                />
              )}
              <PageLink to={rulePath(related.id)} className="btn">
                Открыть правило <Icon name="diagonal" />
              </PageLink>
            </>
          ) : rules && observed.present && permitted ? (
            <PageLink className="btn" to={"/rules/new?folder=" + f.id}>
              Создать правило
            </PageLink>
          ) : (
            <p>{rules ? "Без расписания" : "Правила недоступны"}</p>
          )}
          <PageLink className="text-link" to={copyHistory(f.node_id, f.id)}>
            История папки →
          </PageLink>
        </section>
      </div>
      {error && (
        <ErrorNotice
          message={error}
          onRetry={() => {
            setPoll((x) => x + 1);
            onRefresh();
          }}
        />
      )}
      {manualState === "sending" && <p role="status">Отправляем запрос…</p>}
      {manualState === "unconfirmed" && (
        <div>
          <p>Ответ на предыдущую команду не подтверждён.</p>
          <button type="button" className="btn" disabled={busy}
            onClick={() => void runManual(() => provider.retryManual(id), true)}>
            Повторить исходный запрос
          </button>
        </div>
      )}
      {attempt && (
        <section className="panel" role="status" aria-label="Результат команды">
          <Badge value={attempt.status} />
          <p>
            {attempt.status === "pending"
              ? "Ожидаем отдельной проверки исполнителя."
                : attempt.status === "unknown"
                  ? "Не удалось подтвердить применение команды."
                  : attempt.error_code ?? formatTime(attempt.verified_at)}
          </p>
          <PageLink className="text-link" to={attemptPath(attempt.id)}>
            Открыть попытку
          </PageLink>
        </section>
      )}
    </>
  );
}
