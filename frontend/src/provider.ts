import type {
  AnalyticsSummary,
  AgentInvitation,
  AgentInvitationRequest,
  LocalInvitation,
  DeviceAgent,
  DirectControlRule,
  InventoryView,
  StorageChange,
  StorageSettings,
  TransferTicket,
  Connection,
  NodeChange,
  FolderAlerts,
  NotificationReceipt,
  NotificationSettings,
  ScopedFolder,
  ObserverAccount,
  ObserverReview,
  AnalyticsQuery,
  EventQuery,
  DeliveryPolicy,
  DeliverySummary,
  DeliveryVersion,
  Execution,
  ExecutionQuery,
  Folder,
  FolderTopology,
  ManualPause,
  ManualRequestState,
  TopologySource,
  Node,
  Page,
  Provider,
  Rule,
  RuleInput,
  Session,
  SyncEvent,
} from "./types";
import { ProviderError } from "./types";
import { shareResponse, type ShareAction } from "./sharing/contract";
import { parseMaintenance } from "./maintenance/contract";

export function canPauseFolder(folder: Folder, node?: Node) {
  if (!node?.enabled || node.id !== folder.node_id) return false;
  if (!node.via_agent) return node.allow_commands === true;
  return node.api_status === "ok" && !node.is_stale && folder.present && !folder.is_stale &&
    !!folder.agent_access?.agent_id && folder.agent_access.can_pause === true;
}

export type StoredFile = {
  id: string;
  name: string;
  filename: string;
  size: number;
  type: string;
  modified: string;
  sha256: string;
};
export type GatewayCatalog = {
  topology: FolderTopology;
  configured_peer_ids: string[];
  items: StoredFile[];
};
export type UploadPart = {
  id: string;
  name: string;
  size: number;
  offset: number;
  sha256: string;
  data: string;
};
export type UploadProgress = {
  next_offset: number;
  saved: StoredFile | null;
};

function gatewayPath(folderId: string) {
  return `/api/files/${encodeURIComponent(folderId)}`;
}

function directPath(folderId: string) {
  return `/api/direct-files/${encodeURIComponent(folderId)}`;
}

export type SyncStatus = {
  paused: boolean | null;
  indexed: boolean | null;
  peers: {
    name: string;
    state: "available" | "waiting" | "unknown" | "offline" | "paused";
  }[];
};

const messages: Record<string, string> = {
  desktop_unavailable: "Не удалось включить системные оповещения. Проверьте разрешение на этом компьютере.",
  notification_disabled: "Сначала включите подписку на уведомления для этой папки.",
  agent_conflict: "Проверьте отпечаток и состояние регистрации. Для нового приглашения отзовите прежнюю заявку.",
  invitation_expired: "Срок приглашения истёк. Отзовите его и создайте новое.",
  storage_confirmation_required: "Настройки хранения изменились. Проверьте текущий режим и состав обмена.",
  server_copy_unconfigured: "Сначала настройте серверную копию для этой папки.",
  server_copy_attached: "Сначала отсоедините папку в Syncthing на VPS и исключите VPS из группы обмена.",
  detach_unverified: "Сервер не смог подтвердить отсоединение папки от VPS. Проверьте связь и конфигурацию Syncthing.",
  direct_member_invalid: "Выберите подтверждённые устройства с файловым доступом к этой папке. VPS не может входить в прямой обмен.",
  direct_file_unavailable: "Устройство или свежая сверка этой версии недоступны.",
  direct_file_missing: "Папка или разрешение на прямую передачу недоступны.",
  storage_full: "Для новых файлов на стенде нет места.",
  folder_unavailable: "Тестовая папка отключена или недоступна.",
  storage_unavailable: "Папка на сервере временно недоступна.",
  file_target_unavailable: "Для этой копии файловый шлюз недоступен.",
  file_source_unavailable: "Файловый шлюз не смог связаться с источником.",
  upload_missing: "Загрузка отсутствует или истекло время её хранения.",
  delivery_unavailable: "История этой копии недоступна.",
  unknown_delivery_recipient: "Состав наблюдаемых устройств изменился. Обновите список получателей.",
  file_changed: "Файл изменился. Обновите список и откройте копию заново.",
  file_missing: "Файл больше не доступен. Обновите список.",
  invalid_file: "Не удалось проверить содержимое файла. Выберите другой файл.",
  upload_conflict: "Передача прервалась. Обновите список и повторите загрузку.",
  upload_busy: "Слишком много одновременных загрузок. Попробуйте позже.",
  invalid_credentials: "Неверный логин или пароль.",
  authentication_required: "Сессия завершена. Войдите снова.",
  auth_not_configured: "Администратор ещё не настроен на сервере.",
  csrf_invalid: "Сессия изменилась. Войдите снова перед сохранением.",
  origin_forbidden: "Адрес интерфейса не разрешён сервером.",
  login_rate_limited: "Слишком много попыток входа. Повторите через минуту.",
  version_conflict: "Правило уже изменено. Перечитайте данные перед повтором.",
  active_rule_conflict: "У папки уже есть активное правило.",
  operation_in_progress: "Для этой папки уже выполняется операция.",
  manual_retry_required: "Сначала повторите исходный запрос для этой папки.",
  connection_not_allowed: "Подключение больше недоступно. Обновите список.",
  connection_already_registered:
    "Устройство уже зарегистрировано. Проверьте список устройств, включая отключённые.",
  upstream_timeout:
    "Устройство не ответило вовремя. Проверьте связь и повторите попытку.",
  upstream_unreachable:
    "Устройство недоступно. Проверьте сеть и запуск Syncthing.",
  upstream_auth_error:
    "Syncthing отклонил подключение. Проверьте доступ на сервере.",
  upstream_invalid_response:
    "Не удалось проверить устройство. Сверьте Device ID и настройки подключения на сервере.",
  identity_mismatch:
    "Идентификатор устройства изменился. Сверьте Device ID на сервере.",
  node_disabled: "Узел отключён от управления.",
  commands_disabled: "Для этого узла доступно только наблюдение.",
  invalid_expiry: "Укажите время окончания в будущем.",
  rule_disabled: "Правило уже выключено. Обновите данные.",
  invalid_timezone: "Укажите существующий часовой пояс IANA.",
  invalid_window: "Начало и конец окна должны различаться.",
  invalid_period: "Начало периода должно быть раньше конца.",
  validation_error: "Проверьте значения полей формы.",
  service_unavailable: "Сервер временно недоступен. Повторите запрос позже.",
};

type ManualRequest = {
  body: ManualPause & { idempotency_key: string };
  state: Exclude<ManualRequestState, "idle">;
};

class ApiSession {
  localCenter = false;
  desktop = false;
  user?: Session["user"];
  csrfToken: string | null = null;
  readonly resumeKeys = new Map<string, string>();
  readonly manualRequests = new Map<string, ManualRequest>();
  readonly manualListeners = new Set<() => void>();

  setManualRequest(folderId: string, value: ManualRequest | null) {
    if (value) this.manualRequests.set(folderId, value);
    else this.manualRequests.delete(folderId);
    this.manualListeners.forEach((listener) => listener());
  }

  clearAuthentication(clearContext = true) {
    if (clearContext) {
      this.localCenter = this.desktop = false;
      try {
        if (sessionStorage.getItem("scc-setup") === "desktop-v1")
          sessionStorage.removeItem("scc-setup");
        sessionStorage.removeItem("scc-return-maintenance");
      } catch { /* Session end always clears the in-memory state. */ }
    }
    this.csrfToken = null;
    this.user = undefined;
    this.resumeKeys.clear();
    this.manualRequests.clear();
    this.manualListeners.forEach((listener) => listener());
  }
}

export class ApiProvider implements Provider {
  readonly mode = "api" as const;

  constructor(
    private readonly fileFolderId?: string,
    private readonly session = new ApiSession(),
  ) {}

  // Catalog reads belong to this screen. Authentication and manual requests
  // are shared across the workspace.
  forFileFolder(folderId: string) {
    return new ApiProvider(folderId, this.session);
  }

  private async request<T>(
    path: string,
    { expectAccepted, verifyWindow, ...options }: RequestInit & { expectAccepted?: boolean; verifyWindow?: boolean } = {},
    timeoutMs = 20_000,
  ): Promise<T> {
    const headers = new Headers(options.headers);
    if (options.body) headers.set("Content-Type", "application/json");
    if (options.method && options.method !== "GET" && this.session.csrfToken)
      headers.set("X-CSRF-Token", this.session.csrfToken);
    const controller = new AbortController();
    const abort = () => controller.abort();
    if (options.signal?.aborted) abort();
    else options.signal?.addEventListener("abort", abort, { once: true });
    const timeout = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetch(path, {
        ...options,
        credentials: "same-origin",
        headers,
        signal: controller.signal,
      });
      if (path === "/api/auth/login" || path === "/api/auth/me") {
        const local = response.ok && response.headers.get("X-SCC-Local-Center") === "1";
        const desktop = local && response.headers.get("X-SCC-Desktop") === "1" &&
          typeof location !== "undefined" && location.protocol === "http:" && location.hostname === "127.0.0.1";
        if (verifyWindow) {
          if (response.ok && !desktop)
            throw new ProviderError("Откройте SCC заново.", "setup_required");
        } else {
          this.session.localCenter = local;
          this.session.desktop = desktop;
        }
      }
      if (expectAccepted && response.ok) {
        if (response.status === 202) return undefined as T;
        throw new ProviderError("Очередь не подтверждена.", "invalid_response");
      }
      if (response.status === 204) return undefined as T;
      const payload = await response.json().catch(() => undefined);
      const peerAction = path.startsWith("/_desktop/peer/");
      if (!response.ok) {
        if (response.status === 401) this.session.clearAuthentication();
        const code = (peerAction || path.startsWith("/_desktop/import/")) && typeof payload?.detail === "string"
          ? payload.detail : payload?.error?.code ?? "request_failed";
        const fallback =
          response.status === 404
            ? "Этот раздел API ещё не подключён на сервере."
            : "Не удалось выполнить запрос. Повторите позже.";
        throw new ProviderError(
          messages[code] ?? fallback,
          code,
          response.status,
        );
      }
      if (peerAction && response.status === 200 && payload === null) return payload as T;
      if (!payload || typeof payload !== "object")
        throw new ProviderError(
          "Сервер вернул некорректный ответ.",
          "invalid_response",
        );
      return payload as T;
    } catch (error) {
      if (isProviderError(error)) throw error;
      throw new ProviderError(
        "Нет ответа сервера. Проверьте подключение и повторите запрос.",
        "network_error",
      );
    } finally {
      clearTimeout(timeout);
      options.signal?.removeEventListener("abort", abort);
    }
  }
  get currentUser() {
    return this.session.user;
  }
  async currentSession() {
    const session = await this.request<Session>("/api/auth/me");
    this.session.user = session.user;
    this.session.csrfToken = session.csrf_token;
    return session;
  }
  async login(login: string, password: string) {
    const session = await this.request<Session>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ login, password }),
    });
    this.session.clearAuthentication(false);
    this.session.user = session.user;
    this.session.csrfToken = session.csrf_token;
    return session;
  }
  async logout() {
    await this.request<void>("/api/auth/logout", { method: "POST" });
    this.session.clearAuthentication();
  }
  private async all<T>(path: string, signal?: AbortSignal): Promise<T[]> {
    const items: T[] = [];
    for (let offset = 0; ; offset += 100) {
      const page = await this.request<Page<T>>(
        `${path}?limit=100&offset=${offset}`, { signal },
      );
      if (!Array.isArray(page.items) || !Number.isInteger(page.total))
        throw new ProviderError(
          "Некорректная страница данных.",
          "invalid_response",
        );
      items.push(...page.items);
      if (!page.items.length || offset + page.items.length >= page.total)
        return items;
    }
  }
  get desktop() {
    return this.session.desktop && !!this.currentUser;
  }
  async verifyDesktopOwner(account: Session["user"] | undefined, signal: AbortSignal) {
    const token = this.session.csrfToken;
    const denied = new ProviderError("Повторите вход владельца.", "setup_required");
    // Administrator is the default and may be omitted by the session DTO.
    const owner = (user?: Session["user"]) => !!user?.id &&
      (user.role === undefined || user.role === "administrator");
    if (!account || !this.desktop || !token || !owner(account) || this.currentUser !== account) throw denied;
    const live = await this.request<Session>("/api/auth/me", {
      verifyWindow: true, signal, mode: "same-origin", redirect: "error", cache: "no-store",
    }, 5000);
    if (signal.aborted || !this.desktop || account !== this.currentUser ||
        !owner(live?.user) || live.user.id !== account.id ||
        token !== live.csrf_token || token !== this.session.csrfToken) throw denied;
  }
  async desktopPreferences(signal: AbortSignal, value?: import("./identity").Settings) {
    if (!this.desktop || !this.session.csrfToken)
      throw new ProviderError("Войдите в приложение.", "setup_required");
    return this.request<import("./identity").Settings>("/_desktop/preferences", {
      method: value ? "PUT" : "GET",
      body: value ? JSON.stringify(value) : undefined,
      signal, mode: "same-origin", redirect: "error", cache: "no-store",
    }, 5000);
  }
  get localCenter() {
    return this.session.localCenter;
  }
  private maintenanceOptions() {
    if (!this.localCenter || !this.currentUser || this.currentUser.role === "operator" ||
        !this.session.csrfToken)
      throw new ProviderError("Нужен вход владельца на компьютере центра.", "setup_required");
    return { headers: this.localHeaders(), redirect: "error", cache: "no-store", mode: "same-origin" } as const;
  }
  async maintenance(signal: AbortSignal) {
    return parseMaintenance(await this.request<unknown>("/setup/maintenance", {
      ...this.maintenanceOptions(), signal,
    }));
  }
  async queueBackup() {
    await this.request<void>("/setup/maintenance/backup", {
      ...this.maintenanceOptions(), method: "POST", expectAccepted: true,
    });
  }
  listObservers(signal?: AbortSignal) {
    return this.all<ObserverAccount>("/api/access/operators", signal);
  }
  createObserver(login: string, password: string) {
    return this.request<ObserverAccount>("/api/access/operators", {
      method: "POST",
      body: JSON.stringify({ login, password }),
    });
  }
  async observerReview(id: string, signal?: AbortSignal) {
    const review = await this.request<ObserverReview>(
      `/api/access/operators/${encodeURIComponent(id)}/review`,
      { signal },
    );
    if (
      review.account?.id !== id ||
      typeof review.account.login !== "string" ||
      typeof review.account.is_active !== "boolean" ||
      !Array.isArray(review.assignments) ||
      review.assignments.some((a) =>
        typeof a?.folder_id !== "string" || !a.label || !a.device ||
        typeof a.permissions?.view_status !== "boolean" ||
        typeof a.permissions.read_files !== "boolean" ||
        typeof a.permissions.upload_files !== "boolean" ||
        typeof a.permissions.manage_folder !== "boolean"
      )
    ) throw new ProviderError("Не удалось проверить права наблюдателя.", "invalid_response");
    return review;
  }
  changeObserver(folder: string, expected: ObserverReview, action: "allow" | "revoke" | "disable") {
    const account = `/api/access/operators/${encodeURIComponent(expected.account.id)}`;
    if (action === "disable")
      return this.request<ObserverAccount>(account, {
        method: "PATCH",
        body: JSON.stringify({ is_active: false }),
      });
    return this.request<void>(
      `${account}/folders/${encodeURIComponent(folder)}/observation`,
      { method: "PUT", body: JSON.stringify({ action, expected }) },
    );
  }
  listAccessibleFolders(signal?: AbortSignal) {
    return this.all<ScopedFolder>("/api/access/folders", signal);
  }
  folderAlerts(folderId: string, signal?: AbortSignal) {
    return this.request<FolderAlerts>(
      `/api/delivery-alerts/${encodeURIComponent(folderId)}`, { signal },
    );
  }
  async notificationAlerts(folderId: string, signal?: AbortSignal) {
    try {
      const alerts = await this.request<FolderAlerts>(
        `/api/notifications/${encodeURIComponent(folderId)}/alerts`,
        { signal, cache: "no-store" },
      );
      if (
        alerts.folder_id !== folderId ||
        !Array.isArray(alerts.items) ||
        !Array.isArray(alerts.journal)
      )
        throw new ProviderError("Не удалось проверить данные этой копии.", "invalid_response");
      return alerts;
    } catch (error) {
      if (isProviderError(error) && error.status === 404)
        throw new ProviderError("Нет доступа к диагностике этой копии.", error.code, 404);
      throw error;
    }
  }
  notificationSettings(folderId: string, signal?: AbortSignal) {
    return this.request<NotificationSettings>(
      `/api/notifications/${encodeURIComponent(folderId)}/settings`, { signal },
    );
  }
  desktopAlerts(folderId: string, signal?: AbortSignal) {
    return this.request<{ available: boolean; enabled: boolean }>(
      `/api/delivery-alerts/${encodeURIComponent(folderId)}/desktop`,
      { signal },
    );
  }
  saveDesktopAlerts(folderId: string, enabled: boolean) {
    return this.request<{ available: boolean; enabled: boolean }>(
      `/api/delivery-alerts/${encodeURIComponent(folderId)}/desktop`,
      { method: "PUT", body: JSON.stringify({ enabled }) },
    );
  }
  saveNotificationSettings(folderId: string, settings: NotificationSettings) {
    return this.request<NotificationSettings>(
      `/api/notifications/${encodeURIComponent(folderId)}/settings`,
      { method: "PUT", body: JSON.stringify(settings) },
    );
  }
  testNotification(folderId: string, eventId: string) {
    return this.request<NotificationReceipt>(
      `/api/notifications/${encodeURIComponent(folderId)}/test`,
      { method: "POST", body: JSON.stringify({ event_id: eventId }) },
    );
  }
  notificationReceipt(folderId: string, id: string, signal?: AbortSignal) {
    return this.request<NotificationReceipt>(
      `/api/notifications/${encodeURIComponent(folderId)}/deliveries/${encodeURIComponent(id)}`,
      { signal },
    );
  }
  fileTarget() {
    return this.request<{ folder_id: string }>("/api/demo-files/target");
  }
  async listFiles() {
    const expected = this.fileFolderId;
    const catalog = await this.request<{
      folder_id: string;
      items: StoredFile[];
    }>("/api/demo-files");
    if (!expected || catalog.folder_id !== expected)
      throw new ProviderError(
        "Изменилась папка файлов. Обновите страницу.",
        "folder_mismatch",
      );
    return catalog;
  }
  fileStatus(id: string, sha256: string) {
    return this.request<SyncStatus>(
      `/api/demo-files/${encodeURIComponent(id)}/sync?sha256=${encodeURIComponent(sha256)}`,
    );
  }
  filePart(id: string, offset: number, sha256: string, signal?: AbortSignal) {
    return this.request<{ data: string }>(
      `/api/demo-files/${encodeURIComponent(id)}?offset=${offset}&sha256=${encodeURIComponent(sha256)}`,
      { signal },
    );
  }
  uploadPart(part: UploadPart) {
    return this.request<{ saved: StoredFile | null }>("/api/demo-files", {
      method: "POST",
      body: JSON.stringify(part),
    });
  }
  async gatewayCatalog(folderId: string, signal?: AbortSignal) {
    const catalog = await this.request<GatewayCatalog>(gatewayPath(folderId), { signal });
    if (catalog.topology?.folder_id !== folderId)
      throw new ProviderError("Ответ относится к другой копии папки.", "folder_mismatch");
    if (
      !Array.isArray(catalog.topology.participants) ||
      !Array.isArray(catalog.configured_peer_ids) ||
      !Array.isArray(catalog.items)
    )
      throw new ProviderError("Каталог файлов не получен.", "invalid_response");
    return catalog;
  }
  gatewayFilePart(folderId: string, id: string, offset: number, sha256: string, signal: AbortSignal) {
    const query = new URLSearchParams({ offset: String(offset), sha256 });
    return this.request<{ data: string }>(
      `${gatewayPath(folderId)}/${encodeURIComponent(id)}?${query}`,
      { signal },
    );
  }
  gatewayUploadPart(folderId: string, part: UploadPart, signal: AbortSignal) {
    return this.request<UploadProgress>(`${gatewayPath(folderId)}/uploads`, {
      method: "POST",
      body: JSON.stringify(part),
      signal,
    });
  }
  gatewayUploadStatus(folderId: string, id: string, signal: AbortSignal) {
    return this.request<UploadProgress>(
      `${gatewayPath(folderId)}/uploads/${encodeURIComponent(id)}`,
      { signal },
    );
  }
  gatewayCancelUpload(folderId: string, id: string, signal: AbortSignal) {
    return this.request<void>(
      `${gatewayPath(folderId)}/uploads/${encodeURIComponent(id)}`,
      { method: "DELETE", signal },
    );
  }
  private localHeaders() {
    if (this.desktop && this.currentUser?.role !== "operator") return { "X-SCC-Setup": "desktop-v1" };
    // The setup key is scoped to the loopback wizard, never to the public API.
    const key = location.protocol === "http:" && location.hostname === "127.0.0.1"
      ? sessionStorage.getItem("scc-setup") : null;
    if (!key) throw new ProviderError("Откройте SCC на компьютере с центром.", "setup_required");
    return { "X-SCC-Setup": key };
  }
  hasLocalSetup() {
    if (this.desktop) return this.currentUser?.role !== "operator";
    try {
      return location.protocol === "http:" && location.hostname === "127.0.0.1" &&
        !!sessionStorage.getItem("scc-setup");
    } catch {
      return false;
    }
  }
  async pausePermission(
    action: "status" | "request" | "stop", copy: string, agent: string, operation?: string,
    signal?: AbortSignal,
  ) {
    const data = await this.request<{copy: string; agent: string; operation: string | null; status: string}>(
      "/setup/share/pause-" + action, {
        method: "POST", headers: this.localHeaders(), signal, redirect: "error", cache: "no-store",
        body: JSON.stringify({copy, agent, operation}),
      });
    if (data.copy !== copy || data.agent !== agent ||
        !["idle", "waiting", "confirming", "granted", "declined", "expired", "revoked"].includes(data.status) ||
        (data.status !== "idle" && typeof data.operation !== "string"))
      throw new ProviderError("Не удалось проверить разрешение.", "invalid_response");
    return data;
  }
  async shareStatus(signal: AbortSignal) {
    return shareResponse(await this.request<unknown>("/setup/share/status", {
      signal, headers: this.localHeaders(), redirect: "error", cache: "no-store",
    }));
  }
  async changeShare(change: ShareAction) {
    const { action, ...fields } = change;
    const headers = new Headers(this.localHeaders());
    if (this.desktop && action === "start" && !change.folder) {
      const account = this.currentUser;
      const ticket = await this.request<{ v: number; action: string; purpose: string; id: string }>(
        "/setup/share/picker", {
          method: "POST", headers, redirect: "error", cache: "no-store", body: JSON.stringify(fields),
        }, 5000);
      if (!ticket || ticket.v !== 1 || ticket.action !== "pick" || ticket.purpose !== "folder" ||
          typeof ticket.id !== "string" || !/^[a-f0-9]{32}$/.test(ticket.id) ||
          !this.desktop || account !== this.currentUser)
        throw new ProviderError("Повторите выбор папки в текущем окне SCC.", "invalid_response");
      headers.set("X-SCC-Picker", ticket.id);
    }
    return shareResponse(await this.request<unknown>("/setup/share/" + action, {
      method: "POST", headers, redirect: "error", cache: "no-store",
      body: JSON.stringify(fields),
    }, action === "start" ? 210_000 : 60_000));
  }
  async localInvitation(signal: AbortSignal) {
    const data = await this.request<LocalInvitation>("/setup/lan/status", {
      signal, headers: this.localHeaders(), redirect: "error", cache: "no-store",
    });
    if (!Number.isInteger(data.expires) || data.expires < 0 ||
        !Array.isArray(data.codes) || data.codes.some(code => typeof code !== "string") ||
        (data.proof !== null && !/^[0-9A-F]{4}( [0-9A-F]{4}){3}$/.test(data.proof)) ||
        typeof data.approved !== "boolean" || typeof data.unavailable !== "boolean") {
      throw new ProviderError("Не удалось проверить приглашение.", "invalid_response");
    }
    return data;
  }
  changeLocalInvitation(action: "invite" | "approve" | "cancel", proof?: string) {
    return this.request<void>("/setup/lan/" + action, {
      method: "POST", headers: this.localHeaders(), redirect: "error",
      body: JSON.stringify(action === "approve" ? { proof } : {}),
    });
  }
  listAgents(signal?: AbortSignal) {
    return this.all<DeviceAgent>("/api/agents", signal);
  }
  agentStatus(id: string, signal: AbortSignal) {
    return this.request<DeviceAgent>(`/api/agents/${encodeURIComponent(id)}`, {
      signal, mode: "same-origin", redirect: "error", cache: "no-store",
    });
  }
  inviteAgent(input: AgentInvitationRequest) {
    return this.request<AgentInvitation>("/api/agents", {
      method: "POST", body: JSON.stringify(input),
    });
  }
  confirmAgent(id: string, fingerprint: string, nodeId?: string) {
    return this.request<DeviceAgent>(`/api/agents/${encodeURIComponent(id)}/confirm`, {
      method: "POST", body: JSON.stringify({ fingerprint, node_id: nodeId }),
    });
  }
  revokeAgent(id: string) {
    return this.request<DeviceAgent>(`/api/agents/${encodeURIComponent(id)}/revoke`, { method: "POST" });
  }
  async storageMode(folderId: string, signal: AbortSignal) {
    const data = await this.request<StorageSettings>(`${directPath(folderId)}/storage`, { signal });
    if ((data.mode !== "server_copy" && data.mode !== "device_only") ||
        !Number.isInteger(data.revision) || !Array.isArray(data.members))
      throw new ProviderError("Не удалось прочитать режим хранения.", "invalid_response");
    return data;
  }
  changeStorage(folderId: string, input: StorageChange, signal: AbortSignal) {
    return this.request<StorageSettings>(`${directPath(folderId)}/storage`, {
      method: "PUT", body: JSON.stringify(input), signal,
    });
  }
  async localImport(copy: string, command: { action: "status" | "pick" } |
    { action: "cancel"; id: string } | { action: "publish"; id: string; confirm_write: true },
    signal: AbortSignal) {
    const owner = this.currentUser;
    if (!this.desktop || !owner || (owner.role !== undefined && owner.role !== "administrator") ||
        !this.session.csrfToken)
      throw new ProviderError("Войдите как владелец центра.", "setup_required");
    const { action, ...fields } = command;
    const result = await this.request<unknown>("/_desktop/import/" + action, {
      ...this.maintenanceOptions(), method: "POST", signal, body: JSON.stringify({ copy, ...fields }),
    }, action === "pick" ? 190_000 : 25_000);
    if (!this.desktop || this.currentUser !== owner)
      throw new ProviderError("Сеанс изменился.", "setup_required");
    return result;
  }
  async peerTransfer(command: import("./desktop/files/peer").PeerCommand, signal: AbortSignal) {
    const owner = this.currentUser;
    if (!this.desktop || !owner || (owner.role !== undefined && owner.role !== "administrator"))
      throw new ProviderError("Войдите как владелец центра.", "setup_required");
    const { action, ...fields } = command;
    const result = await this.request<unknown>("/_desktop/peer/" + action, {
      ...this.maintenanceOptions(), method: "POST", signal, body: JSON.stringify(fields),
    }, action === "send" || action === "fetch" ? 190_000 : 25_000);
    if (!this.desktop || this.currentUser !== owner)
      throw new ProviderError("Сеанс изменился.", "setup_required");
    return result;
  }
  directUpload(folderId: string, input: { name: string; size: number; sha256: string }, signal: AbortSignal) {
    return this.request<TransferTicket>(`${directPath(folderId)}/uploads`, {
      method: "POST", body: JSON.stringify(input), signal,
    });
  }
  directDownload(folderId: string, versionId: string, deviceId: string, signal: AbortSignal) {
    return this.request<TransferTicket>(
      `${directPath(folderId)}/versions/${encodeURIComponent(versionId)}/download/${encodeURIComponent(deviceId)}`,
      { method: "POST", signal },
    );
  }
  async inventory(folderId: string, signal: AbortSignal) {
    const data = await this.request<InventoryView>(directPath(folderId) + "/inventory", { signal });
    const names = (values: unknown) => Array.isArray(values) && values.every((name) => typeof name === "string");
    if (!Array.isArray(data?.devices) || !names(data.conflicts) ||
        new Set(data.devices.map((item) => item?.agent_id)).size !== data.devices.length ||
        !data.devices.every((item) => typeof item?.agent_id === "string" && names(item.pending) &&
          ["initial", "complete", "settling", "unavailable", "limit", "unknown"].includes(item.status) &&
          (item.observed_at === null || typeof item.observed_at === "string")))
      throw new ProviderError("Нет свежих сведений о папке.", "invalid_response");
    return data;
  }

  async controlRule(folderId: string, signal: AbortSignal, rule?: DirectControlRule) {
    const data = await this.request<DirectControlRule>(directPath(folderId) + "/control", {
      signal, ...(rule && { method: "PUT", body: JSON.stringify(rule) }),
    });
    if (!Number.isSafeInteger(data?.revision) || data.revision < 0 ||
        !Number.isSafeInteger(data.storage_revision) || data.storage_revision < 1 ||
        !Array.isArray(data.required_device_ids) || !data.required_device_ids.every((id) => typeof id === "string") ||
        (data.minutes !== null && (!Number.isInteger(data.minutes) || data.minutes < 1 || data.minutes > 43200)))
      throw new ProviderError("Не удалось прочитать правило папки.", "invalid_response");
    return data;
  }

  async deliveryHistory(folderId: string, offset: number, signal: AbortSignal, direct = false) {
    const path = direct ? `${directPath(folderId)}/history` : `/api/deliveries/${encodeURIComponent(folderId)}`;
    const page = await this.request<Page<DeliveryVersion> & { summary?: DeliverySummary }>(
      `${path}?limit=100&offset=${offset}`, { signal },
    );
    if (!Array.isArray(page.items) || !Number.isInteger(page.total) || page.offset !== offset)
      throw new ProviderError("История доставки не получена.", "invalid_response");
    return page;
  }
  saveDeliveryPolicy(folderId: string, versionId: string, policy: DeliveryPolicy, signal: AbortSignal, direct = false) {
    const path = direct ? `${directPath(folderId)}/versions` : `/api/deliveries/${encodeURIComponent(folderId)}`;
    return this.request<DeliveryVersion>(`${path}/${encodeURIComponent(versionId)}`, {
      method: "PATCH", body: JSON.stringify(policy), signal,
    });
  }
  listNodes() {
    return this.all<Node>("/api/nodes");
  }
  listFolders(nodeId: string, signal?: AbortSignal) {
    return this.all<Folder>(`/api/nodes/${encodeURIComponent(nodeId)}/folders`, signal);
  }
  listConnections() {
    return this.all<Connection>("/api/connections");
  }
  registerNode(reference: string, name: string) {
    return this.request<Node>("/api/nodes", {
      method: "POST",
      body: JSON.stringify({ connection_ref: reference, display_name: name }),
    });
  }
  changeNode(id: string, change: NodeChange) {
    return this.request<Node>(`/api/nodes/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(change),
    });
  }
  private readTopology(folder: Pick<Folder, "node_id" | "id">) {
    const node = encodeURIComponent(folder.node_id);
    const id = encodeURIComponent(folder.id);
    return this.request<FolderTopology>(
      `/api/topology/nodes/${node}/folders/${id}`,
    );
  }
  async getTopology(folder: TopologySource) {
    const data = await this.readTopology(folder);
    const anchors = Array.isArray(data.participants)
      ? data.participants.filter((p) => p?.relationship === "anchor")
      : [];
    if (
      data.node_id !== folder.node_id ||
      data.folder_id !== folder.id ||
      data.syncthing_folder_id !== folder.syncthing_folder_id ||
      anchors.length !== 1 ||
      data.participants.some(
        (p) =>
          !p ||
          !["anchor", "confirmed", "incomplete", "ambiguous"].includes(
            p.relationship,
          ),
      ) ||
      anchors[0].node_id !== folder.node_id ||
      anchors[0].folder_id !== folder.id
    ) {
      throw new ProviderError(
        "Не удалось сверить состав обмена с выбранной папкой.",
        "invalid_topology",
      );
    }
    return data;
  }
  async listPeerIds(
    folders: Pick<Folder, "node_id" | "id">[],
    signal?: AbortSignal,
  ) {
    const ids = new Set<string>();
    for (const folder of folders) {
      if (signal?.aborted) break;
      try {
        const { participants } = await this.readTopology(folder);
        // A12 marks unregistered peers as stale. Check the source copy instead.
        const anchor = participants.find((p) => p.relationship === "anchor");
        if (
          anchor?.node_id !== folder.node_id ||
          anchor.folder_id !== folder.id ||
          anchor.is_stale !== false
        )
          continue;
        for (const peer of participants) {
          if (peer.node_id === null && peer.device_id) ids.add(peer.device_id);
        }
      } catch (e) {
        if (!isProviderError(e) || e.status !== 404) throw e;
        // A folder may disappear between reads. A11 alone has no topology route.
        if (e.code !== "folder_not_found") break;
      }
    }
    return [...ids];
  }
  listRules() {
    return this.all<Rule>("/api/rules");
  }
  private historyPage<T>(path: string, query: ExecutionQuery | EventQuery) {
    const params = new URLSearchParams({ limit: "20", offset: "0" });
    for (const [key, value] of Object.entries(query))
      if (value !== undefined && value !== "") params.set(key, String(value));
    return this.request<Page<T>>(`${path}?${params}`);
  }
  listExecutions(query: ExecutionQuery = {}) {
    return this.historyPage<Execution>("/api/executions", query);
  }
  listEvents(query: EventQuery = {}) {
    return this.historyPage<SyncEvent>("/api/events", query);
  }
  getExecution(id: string) {
    return this.request<Execution>(`/api/executions/${encodeURIComponent(id)}`);
  }
  createRule(input: RuleInput) {
    return this.request<Rule>("/api/rules", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }
  setRuleEnabled(rule: Rule, enabled: boolean) {
    return this.request<Rule>(`/api/rules/${rule.id}`, {
      method: "PATCH",
      body: JSON.stringify({ expected_version: rule.version, enabled }),
    });
  }
  updateRule(rule: Rule, input: RuleInput) {
    const { timezone, days_of_week, start_time, end_time, enabled } = input;
    return this.request<Rule>(`/api/rules/${rule.id}`, {
      method: "PATCH",
      body: JSON.stringify({
        timezone,
        days_of_week,
        start_time,
        end_time,
        enabled,
        expected_version: rule.version,
      }),
    });
  }
  deleteRule(rule: Rule) {
    return this.request<void>(
      `/api/rules/${rule.id}?expected_version=${rule.version}`,
      { method: "DELETE" },
    );
  }
  analytics(query: AnalyticsQuery = {}) {
    const to = new Date();
    const from = new Date(to.getTime() - 86_400_000);
    const params = new URLSearchParams({
      from: query.from || from.toISOString(),
      to: query.to || to.toISOString(),
    });
    if (query.node_id) params.set("node_id", query.node_id);
    if (query.source) params.set("source", query.source);
    return this.request<AnalyticsSummary>(`/api/analytics/summary?${params}`);
  }
  manualRequestState(folderId: string): ManualRequestState {
    return this.session.manualRequests.get(folderId)?.state ?? "idle";
  }

  subscribeManualRequests(listener: () => void): () => void {
    this.session.manualListeners.add(listener);
    return () => {
      this.session.manualListeners.delete(listener);
    };
  }

  async requestManual(command: ManualPause) {
    if (this.manualRequestState(command.folder_id) !== "idle")
      throw new ProviderError(messages.manual_retry_required, "manual_retry_required", 409);
    return this.sendManual({ ...command, idempotency_key: crypto.randomUUID() });
  }

  async retryManual(folderId: string) {
    const saved = this.session.manualRequests.get(folderId);
    if (saved?.state !== "unconfirmed") {
      throw new ProviderError(
        "Исходный запрос недоступен для повтора.",
        "manual_retry_unavailable",
        409,
      );
    }
    return this.sendManual(saved.body);
  }

  private async sendManual(body: ManualRequest["body"]) {
    const folderId = body.folder_id;
    const sending: ManualRequest = { body, state: "sending" };
    this.session.setManualRequest(folderId, sending);
    try {
      const attempt = await this.request<Execution>("/api/executions/manual", {
        method: "POST",
        body: JSON.stringify(body),
      });
      if (
        !attempt.id ||
        attempt.folder_id !== folderId ||
        attempt.desired_paused !== body.desired_paused ||
        (attempt.manual_mode ?? "set") !== body.mode ||
        (body.mode === "override" &&
          Date.parse(attempt.override_expires_at ?? "") !== Date.parse(body.expires_at))
      ) {
        throw new ProviderError("Не удалось сверить принятую команду.", "invalid_response");
      }
      if (this.session.manualRequests.get(folderId) === sending)
        this.session.setManualRequest(folderId, null);
      return attempt;
    } catch (error) {
      if (this.session.manualRequests.get(folderId) === sending) {
        this.session.setManualRequest(
          folderId,
          manualOutcomeUncertain(error) ? { ...sending, state: "unconfirmed" } : null,
        );
      }
      throw error;
    }
  }

  async resume(folderId: string) {
    const key = this.session.resumeKeys.get(folderId) ?? crypto.randomUUID();
    this.session.resumeKeys.set(folderId, key);
    const execution = await this.request<Execution>("/api/executions/resume", {
      method: "POST",
      body: JSON.stringify({ folder_id: folderId, idempotency_key: key }),
    });
    if (
      typeof execution?.id !== "string" ||
      !execution.id ||
      execution.folder_id !== folderId
    ) {
      throw new ProviderError(
        "Сервер вернул некорректную попытку.",
        "invalid_response",
      );
    }
    // The key is only needed until the POST identifies its execution.
    if (this.session.resumeKeys.get(folderId) === key)
      this.session.resumeKeys.delete(folderId);
    return execution;
  }
}
export function isProviderError(error: unknown): error is ProviderError {
  return error instanceof ProviderError;
}
function manualOutcomeUncertain(error: unknown): boolean {
  return !isProviderError(error) || error.status === 0 || error.status === 408 || error.status >= 500;
}
