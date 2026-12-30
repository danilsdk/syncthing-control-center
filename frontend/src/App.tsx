import { useCallback, useEffect, useMemo, useState } from "react";
import { hasLocalSetup, SetupNextStep } from "./setup/SetupNextStep";
import { DesktopOverview, DesktopPreferences, DesktopSettings } from "./desktop/Desktop";
import { MaintenancePanel } from "./maintenance/MaintenancePanel";
import { ShareDialog } from "./sharing/ShareDialog";
import { folderPath } from "./identity";
import { ObserverAccess } from "./access/ObserverAccess";
import { OperatorWorkspace } from "./access/OperatorWorkspace";
import { NotificationForm } from "./alerts/NotificationForm";
import { Devices } from "./devices";
import { MockProvider } from "./mock";
import { ApiProvider, isProviderError } from "./provider";
import type { Folder, Provider, Session } from "./types";
import { ErrorNotice, ResourceNotice, StateCard, useResource } from "./ui";
import { Analytics, History } from "./screens";
import { Overview, PaperFront } from "./overview";
import { FolderCatalog, FolderAppearance, FolderDetail } from "./folders";
import { Rules } from "./rules";
import { RecordDetail } from "./records";
import { Files } from "./files";
import { FolderFiles } from "./files/FolderFiles";
import { Icon } from "./icons";
import { Brand, Mast, sectionName } from "./chrome";
import { PageLink, navigate, useRoute } from "./navigation";

const mode = import.meta.env.VITE_DATA_MODE === "mock" ? "mock" : "api";
function Login({
  provider,
  onLogin,
  initialError,
}: {
  provider: Provider;
  onLogin: (session: Session) => void;
  initialError: string;
}) {
  const [login, setLogin] = useState(mode === "mock" ? "admin" : "");
  const [password, setPassword] = useState(
    mode === "mock" ? "demo-password" : "",
  );
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(initialError);
  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      onLogin(await provider.login(login, password));
      setPassword("");
    } catch (reason) {
      setError(
        reason instanceof Error ? reason.message : "Нет ответа сервера.",
      );
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="scc objects auth">
      <main className="page-a">
        <div className="login-layout">
          <section className="folder-well" aria-hidden="true">
            <PaperFront />
            <div className="folder-head">
              <Icon name="folder" />
              Панель управления
            </div>
            <div className="folder-body">
              <div className="login-wordmark">
                <span className="emblem" />
                <div>
                  Syncthing
                  <br />
                  Control Center
                </div>
              </div>
            </div>
          </section>
          <section className="login-panel">
            <Brand />
            <h1>Войти в систему</h1>
            <form onSubmit={submit} className="form-stack">
              <label>
                Логин
                <input
                  name="username"
                  autoComplete="username"
                  value={login}
                  onChange={(event) => setLogin(event.target.value)}
                  required
                  maxLength={64}
                />
              </label>
              <label>
                Пароль
                <span className="password">
                  <input
                    name="password"
                    type={show ? "text" : "password"}
                    autoComplete="current-password"
                    value={password}
                    onChange={(event) => setPassword(event.target.value)}
                    required
                    maxLength={1024}
                  />
                  <button
                    type="button"
                    aria-label={show ? "Скрыть пароль" : "Показать пароль"}
                    onClick={() => setShow(!show)}
                  >
                    <Icon name="eye" />
                  </button>
                </span>
              </label>
              {error && (
                <div className="form-error" role="alert">
                  {error}
                </div>
              )}
              <button className="btn primary" disabled={busy}>
                {busy ? "Проверяем…" : "Войти"}{" "}
                <span aria-hidden="true">→</span>
              </button>
            </form>
            <div className="login-foot">
              {mode === "mock"
                ? "Демонстрационные данные · пароль не проверяется"
                : "Войдите под своей учётной записью SCC"}
            </div>
          </section>
        </div>
      </main>
    </div>
  );
}
export default function App() {
  const route = useRoute();
  const provider = useMemo<Provider>(
    () => (mode === "mock" ? new MockProvider() : new ApiProvider()),
    [],
  );
  const [session, setSession] = useState<Session | null>(null);
  const [checking, setChecking] = useState(true);
  const [loginError, setLoginError] = useState("");
  const invalidate = useCallback((error: unknown) => {
    if (isProviderError(error) && error.status === 401) {
      setSession(null);
      setLoginError("Сессия завершена. Войдите снова.");
    }
  }, []);
  useEffect(() => {
    let current = true;
    provider
      .currentSession()
      .then((value) => {
        if (current) setSession(value);
      })
      .catch((error) => {
        if (current && !(isProviderError(error) && error.status === 401))
          setLoginError(
            error instanceof Error ? error.message : "Нет ответа сервера.",
          );
      })
      .finally(() => {
        if (current) setChecking(false);
      });
    return () => {
      current = false;
    };
  }, [provider]);
  useEffect(() => {
    if (!session) return;
    const deadline = Date.parse(session.expires_at);
    let timer: ReturnType<typeof setTimeout>;
    function checkExpiry() {
      const remaining = deadline - Date.now();
      if (remaining > 0) {
        // Web timers take a signed 32-bit delay. Recheck the absolute deadline
        // after each interval, including when a sleeping computer resumes.
        timer = setTimeout(checkExpiry, Math.min(remaining, 2_147_483_647));
        return;
      }
      setSession(null);
      setLoginError("Срок сессии истёк. Войдите снова.");
    }
    checkExpiry();
    return () => clearTimeout(timer);
  }, [session]);
  useEffect(() => {
    if (checking) return;
    if (!session && route.section !== "login")
      navigate(
        "/login?next=" +
          encodeURIComponent(location.hash.slice(1) || "/overview"),
        { replace: true },
      );
    if (session && route.section === "login") {
      const next = route.query.get("next") ?? "/overview";
      if (next === "/devices") return navigate(next, { replace: true });
      navigate(
        /^\/(overview|folders|files|rules|history|analytics)([/?]|$)/.test(next)
          ? next
          : "/overview",
        { replace: true },
      );
    }
  }, [checking, session, route.path]);
  if (checking)
    return (
      <main className="session-check">
        <StateCard title="Проверяем сессию…" loading />
      </main>
    );
  if (!session)
    return (
      <Login
        provider={provider}
        initialError={loginError}
        onLogin={(value) => {
          setLoginError("");
          setSession(value);
        }}
      />
    );
  return (
    <DesktopPreferences key={session.csrf_token} provider={provider}>
      {session.user.role === "operator" && provider instanceof ApiProvider ? (
        <OperatorWorkspace
          user={session.user.login}
          provider={provider}
          onFailure={invalidate}
          onLogout={() => setSession(null)}
        />
      ) : (
        <Workspace provider={provider} session={session}
          onFailure={invalidate} onLogout={() => setSession(null)} />
      )}
    </DesktopPreferences>
  );
}
function Workspace({
  provider,
  session,
  onFailure,
  onLogout,
}: {
  provider: Provider;
  session: Session;
  onFailure: (error: unknown) => void;
  onLogout: () => void;
}) {
  const route = useRoute();
  const view = route.section;
  const [revision, setRevision] = useState(0);
  const [logoutError, setLogoutError] = useState("");
  const [sharing, setSharing] = useState(false);
  const [linked, setLinked] = useState<{ id: string; peer: string }>();
  useEffect(() => {
    setSharing(false);
    setLinked(old => old && route.path === "/folders/" + old.id ? old : undefined);
  }, [route.path]);
  // The API omits the default administrator role in session responses.
  const localSetup =
    provider instanceof ApiProvider &&
    (session.user.role ?? "administrator") === "administrator" &&
    (provider.desktop ? provider.hasLocalSetup() : hasLocalSetup());
  const [loggingOut, setLoggingOut] = useState(false);
  const reload = useCallback(() => setRevision((value) => value + 1), []);
  useEffect(() => {
    const refreshVisible = () => { if (!document.hidden) reload(); };
    const timer = setInterval(reload, 30_000);
    window.addEventListener("online", reload);
    document.addEventListener("visibilitychange", refreshVisible);
    return () => {
      clearInterval(timer);
      window.removeEventListener("online", reload);
      document.removeEventListener("visibilitychange", refreshVisible);
    };
  }, [reload]);
  const [unreachable, setUnreachable] = useState(false);
  const loadNodes = useCallback(async (signal: AbortSignal) => {
    try {
      const result = await provider.listNodes();
      if (!signal.aborted) setUnreachable(false);
      return result;
    } catch (error) {
      if (!signal.aborted)
        setUnreachable(isProviderError(error) && (error.code === "network_error" || error.status >= 500));
      throw error;
    }
  }, [provider]);
  const loadRules = useCallback(() => provider.listRules(), [provider]);
  const nodes = useResource(loadNodes, revision, onFailure, true);
  const rules = useResource(loadRules, revision, onFailure, true);
  const loadFolders = useCallback(async () => {
    if (!nodes.data) return { items: [] as Folder[], failures: [] as string[] };
    const pages = await Promise.all(
      nodes.data.map(async (node) => {
        try {
          return { items: await provider.listFolders(node.id), failure: "" };
        } catch (error) {
          if (isProviderError(error) && error.status === 401) throw error;
          return {
            items: [] as Folder[],
            failure: `${node.display_name}: ${error instanceof Error ? error.message : "Нет ответа"}`,
          };
        }
      }),
    );
    return {
      items: pages.flatMap((page) => page.items),
      failures: pages.map((page) => page.failure).filter(Boolean),
    };
  }, [provider, nodes.data]);
  const folders = useResource(loadFolders, revision, onFailure, true);
  useEffect(() => {
    document.title = sectionName(view) + " · Syncthing Control Center";
  }, [view]);
  useEffect(() => {
    if (route.path !== "/folders") {
      window.scrollTo(0, 0);
      document.getElementById("content")?.focus({ preventScroll: true });
    }
  }, [route.path]);
  const logout = async () => {
    setLoggingOut(true);
    setLogoutError("");
    try {
      await provider.logout();
      onLogout();
    } catch (error) {
      onFailure(error);
      setLogoutError(
        error instanceof Error
          ? error.message
          : "Выход не подтверждён сервером.",
      );
    } finally {
      setLoggingOut(false);
    }
  };
  const folderItems = folders.data?.items ?? [];
  // A folder link pins the server target. Recheck it before mounting Files,
  // even when a previous screen already loaded a target for the main menu.
  const requestedFolder =
    view === "files" && !route.id ? route.query.get("folder_id") : null;
  const demoFiles = view === "files" && !route.id;
  const probeFiles = demoFiles || folderItems.some((f) => f.present);
  const loadFileTarget = useCallback(async () => {
    if (!probeFiles || !(provider instanceof ApiProvider)) return null;
    try {
      const { folder_id } = await provider.fileTarget();
      return folder_id ? { id: folder_id, requestedFolder } : null;
    } catch (error) {
      if (isProviderError(error) && error.status === 404) return null;
      throw error;
    }
  }, [provider, probeFiles, requestedFolder]);
  const target = useResource(loadFileTarget, revision, onFailure, true);
  const fileFolderId = target.data?.id;
  const checkingTarget =
    requestedFolder &&
    target.data &&
    target.data.requestedFolder !== requestedFolder;
  const wrongTarget = requestedFolder && requestedFolder !== fileFolderId;
  const screenProvider = useMemo(
    () =>
      demoFiles && fileFolderId && provider instanceof ApiProvider
        ? provider.forFileFolder(fileFolderId)
        : provider,
    [demoFiles, fileFolderId, provider],
  );
  const foldersReady =
    !nodes.loading &&
    !!nodes.data &&
    !folders.loading &&
    !!folders.data &&
    !folders.data.failures.length;
  const data = {
    provider: screenProvider,
    nodes: nodes.data ?? [],
    nodesReady: !!nodes.data,
    folders: folderItems,
    fileFolderId: target.loading && view !== "files" ? undefined : fileFolderId,
    rules: rules.data,
    ready: foldersReady && !rules.loading && !rules.error,
    revision,
    onFailure,
    onRefresh: reload,
  };
  const heading =
    view === "folders" && route.sub === "appearance"
      ? "Оформление папки"
      : view === "history" && route.sub
        ? route.id === "events"
          ? "Событие"
          : "Попытка команды"
        : sectionName(view);
  return (
    <div className="scc objects">
      <a
        className="skip"
        href="#content"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById("content")?.focus();
        }}
      >
        К содержимому
      </a>
      <Mast
        section={view}
        files={!!fileFolderId}
        user={session.user.login}
        logout={() => void logout()}
        busy={loggingOut}
      />
      <main className="page-a" id="content" tabIndex={-1}>
        <header className="title-a">
          <h1>{heading}</h1>
          <div className="right-meta">
            {localSetup && ["folders", "overview", "devices"].includes(view) && !route.sub &&
              (view === "folders" || (nodes.data?.length ?? 0) > 1) && (
                <button className="btn primary share-trigger" aria-haspopup="dialog"
                  onClick={() => { setLinked(undefined); setSharing(true); }}>
                  <Icon name="move"/> Поделиться папкой
                </button>
              )}
            {localSetup && provider instanceof ApiProvider && provider.desktop ? (
              <DesktopSettings logout={() => void logout()} busy={loggingOut} />
            ) : localSetup ? (
              <a className="text-link" href="/setup/">Настройка центра</a>
            ) : (
              <span className="source-label">
                {mode === "mock" ? "Демонстрационные данные" : "Backend API"}
              </span>
            )}
            <button
              className="iconbtn"
              data-tip="Перечитать данные"
              aria-label="Обновить"
              onClick={reload}
            >
              <Icon name="reset" />
            </button>
          </div>
        </header>
        {sharing && localSetup && provider instanceof ApiProvider &&
          <ShareDialog provider={provider} folders={folderItems} nodes={nodes.data ?? []}
            current={view === "folders" ? route.id : undefined} onFailure={onFailure} refresh={reload}
            close={() => setSharing(false)}
            completed={(copy, peer) => {
              setSharing(false);
              setLinked({ id: copy.id, peer });
              navigate(folderPath(copy));
            }} />}
        {linked && view === "folders" && linked.id === route.id &&
          <div className="share-result" role="status">
            <Icon name="check" />
            <span>При настройке связь с «{linked.peer}» подтверждена. Доставку файлов проверьте отдельно.</span>
            <button className="iconbtn" aria-label="Скрыть результат проверки" onClick={() => setLinked(undefined)}>
              <Icon name="close" />
            </button>
          </div>}
        {logoutError && <ErrorNotice message={logoutError} />}
        {unreachable && <p className="notice notice-error" role="status">
          Нет связи с центром. Пока центр остановлен, управление по расписанию прерывается.
          После подключения панель обновится автоматически.
        </p>}
        <ResourceNotice resource={nodes} onRetry={reload} />
        {view !== "analytics" && (
          <>
            <ResourceNotice resource={folders} onRetry={reload} />
            {folders.data?.failures.map((message) => (
              <ErrorNotice key={message} message={message} onRetry={reload} />
            ))}
          </>
        )}
        {["overview", "folders", "rules"].includes(view) && (
          <ResourceNotice resource={rules} onRetry={reload} />
        )}
        {localSetup && view === "overview" && !route.id && provider instanceof ApiProvider && provider.desktop &&
          <DesktopOverview provider={provider} nodes={nodes} folders={folderItems} revision={revision}
            onFailure={onFailure} />}
        {view === "overview" && !route.id && provider instanceof ApiProvider &&
          provider.localCenter && location.protocol === "http:" && location.hostname === "127.0.0.1" &&
          (session.user.role ?? "administrator") === "administrator" && (
            <MaintenancePanel provider={provider} revision={revision} onFailure={onFailure}
              nodes={nodes} refresh={reload} />
          )}
        {localSetup && view === "overview" && !route.id &&
          nodes.data && !nodes.error && nodes.data.length < 2 && (
            <SetupNextStep desktop={provider instanceof ApiProvider && provider.desktop} />
          )}
        <div className="route-enter" key={route.path}>
          {checkingTarget ? (
            <StateCard title="Проверяем папку…" loading />
          ) : demoFiles && (!fileFolderId || wrongTarget) ? (
            target.loading || target.error ? (
              <ResourceNotice resource={target} onRetry={reload} />
            ) : (
              <StateCard
                title={
                  fileFolderId
                    ? "Файлы этой копии недоступны"
                    : "Раздел файлов отключён"
                }
              >
                <PageLink to="/overview">На обзор</PageLink>
              </StateCard>
            )
          ) : (
            <WorkspaceScreen
              route={route}
              data={data}
              foldersReady={foldersReady}
            />
          )}
        </div>
      </main>
    </div>
  );
}

function WorkspaceScreen({
  route,
  data,
  foldersReady,
}: {
  route: ReturnType<typeof useRoute>;
  data: import("./folders").WorkspaceData & { nodesReady: boolean };
  foldersReady: boolean;
}) {
  const missing = (
    <StateCard title="Страница не найдена">
      <PageLink to="/overview">На обзор</PageLink>
    </StateCard>
  );
  if (route.path.split("/").length > 4) return missing;
  switch (route.section) {
    case "devices":
      if (!data.nodesReady) return null;
      return route.id ? (
        missing
      ) : (
        <Devices {...data} foldersReady={foldersReady} />
      );
    case "overview":
      return route.id ? missing : <Overview {...data} />;
    case "files":
      if (route.sub || !(data.provider instanceof ApiProvider)) return missing;
      if (route.id)
        return <FolderFiles {...data} provider={data.provider} folderId={route.id} />;
      return <Files key={data.fileFolderId} {...data} provider={data.provider} />;
    case "analytics":
      return route.id ? missing : <Analytics {...data} />;
    case "rules":
      if (route.sub && (route.sub !== "edit" || route.id === "new"))
        return missing;
      return <Rules {...data} />;
    case "history":
      if (route.id && route.id !== "commands" && route.id !== "events")
        return missing;
      return route.sub ? (
        <RecordDetail {...data} id={route.sub} events={route.id === "events"} />
      ) : (
        <History {...data} />
      );
    case "folders": {
      if (route.sub && route.sub !== "appearance") return missing;
      if (!route.id) return <FolderCatalog {...data} />;
      const folder = data.folders.find((f) => f.id === route.id);
      if (!folder)
        return foldersReady ? (
          <StateCard title="Папка не найдена">
            <PageLink to="/folders">К списку папок</PageLink>
          </StateCard>
        ) : null;
      if (route.sub === "appearance") return <FolderAppearance f={folder} />;
      return (
        <>
          <FolderDetail
            {...data}
            f={folder}
            n={data.nodes.find((n) => n.id === folder.node_id)}
          />
          {data.provider instanceof ApiProvider && data.provider.localCenter && (
            <ObserverAccess
              key={folder.id}
              folder={folder}
              device={data.nodes.find((n) => n.id === folder.node_id)?.display_name}
              provider={data.provider}
              onFailure={data.onFailure}
            />
          )}
          {data.provider instanceof ApiProvider && folder.present && (
            <NotificationForm
              key={folder.id}
              folderId={folder.id}
              provider={data.provider}
              onFailure={data.onFailure}
              deferred
            />
          )}
        </>
      );
    }
    default:
      return missing;
  }
}
