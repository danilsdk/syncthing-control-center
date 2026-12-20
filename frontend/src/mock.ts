import type {
  AnalyticsSummary,
  AnalyticsQuery,
  EventQuery,
  Execution,
  ExecutionQuery,
  Folder,
  FolderParticipant,
  ManualPause,
  TopologySource,
  Node,
  NodeChange,
  Page,
  Provider,
  Rule,
  RuleInput,
  Session,
  SyncEvent,
} from "./types";
import { ProviderError } from "./types";
const nodeId = "11111111-1111-4111-8111-111111111111",
  folderId = "22222222-2222-4222-8222-222222222222",
  ruleId = "33333333-3333-4333-8333-333333333333";
const clone = <T>(value: T): T => structuredClone(value);
export class MockProvider implements Provider {
  readonly mode = "mock" as const;
  private session: Session | null = null;
  private now = new Date().toISOString();
  private nodes: Node[] = [
    {
      id: nodeId,
      allow_commands: true,
      display_name: "Демонстрационный узел A",
      enabled: true,
      syncthing_device_id: "DEMO-A",
      api_status: "ok",
      last_checked_at: this.now,
      last_seen_at: this.now,
      is_stale: false,
      created_at: this.now,
      updated_at: this.now,
    },
    {
      id: "11111111-1111-4111-8111-111111111112",
      display_name: "Демонстрационный узел Б",
      enabled: true,
      syncthing_device_id: "DEMO-B",
      api_status: "ok",
      last_checked_at: this.now,
      last_seen_at: this.now,
      is_stale: false,
      created_at: this.now,
      updated_at: this.now,
    },
  ];
  private folders: Folder[] = [
    {
      id: folderId,
      node_id: nodeId,
      syncthing_folder_id: "shared",
      label: "Рабочие документы",
      present: true,
      actual_paused: null,
      config_observed_at: null,
      runtime_state: null,
      runtime_observed_at: null,
      need_bytes: null,
      pull_errors: null,
      desired_paused: true,
      active_rule_id: ruleId,
      is_stale: true,
    },
    {
      id: "22222222-2222-4222-8222-222222222223",
      node_id: this.nodes[1].id,
      syncthing_folder_id: "shared",
      label: "Рабочие документы",
      present: true,
      actual_paused: false,
      config_observed_at: this.now,
      runtime_state: "syncing",
      runtime_observed_at: this.now,
      need_bytes: 4096,
      pull_errors: 0,
      desired_paused: null,
      active_rule_id: null,
      is_stale: false,
    },
  ];
  private rules: Rule[] = [
    {
      id: ruleId,
      folder_id: folderId,
      timezone: "Europe/Moscow",
      days_of_week: [1, 2, 3, 4, 5],
      start_time: "09:00",
      end_time: "18:00",
      enabled: true,
      version: 2,
      created_at: this.now,
      updated_at: this.now,
    },
  ];
  private executions: Execution[] = [
    {
      id: "44444444-4444-4444-8444-444444444444",
      node_id: nodeId,
      folder_id: folderId,
      source: "rule",
      rule_id: ruleId,
      rule_version: 2,
      desired_paused: true,
      status: "unknown",
      observed_paused: null,
      restart_required: null,
      created_at: this.now,
      completed_at: this.now,
      verified_at: null,
      error_code: "verification_unavailable",
    },
  ];
  private events: SyncEvent[] = [
    {
      id: "66666666-6666-4666-8666-666666666666",
      node_id: nodeId,
      folder_id: folderId,
      kind: "source",
      event_type: "ItemFinished",
      occurred_at: this.now,
      received_at: this.now,
      payload_summary: {},
    },
  ];
  async currentSession() {
    if (!this.session)
      throw new ProviderError("Нужен вход", "authentication_required", 401);
    return clone(this.session);
  }
  async login(login: string): Promise<Session> {
    if (!login.trim()) throw new ProviderError("Введите логин");
    this.session = {
      user: { id: "55555555-5555-4555-8555-555555555555", login },
      csrf_token: "mock-token-in-memory",
      expires_at: new Date(Date.now() + 28_800_000).toISOString(),
    };
    return clone(this.session);
  }
  async logout() {
    this.session = null;
  }
  async listConnections() {
    return [
      {
        connection_ref: "desk",
        display_name: "Рабочий компьютер",
        allow_commands: true,
      },
      { connection_ref: "lab", display_name: "Ноутбук", allow_commands: false },
    ];
  }
  async listPeerIds() {
    return ["DEMO-PEER"];
  }
  async registerNode(reference: string, name: string) {
    const source = (await this.listConnections()).find(
      (c) => c.connection_ref === reference,
    );
    if (!source)
      throw new ProviderError(
        "Подключение недоступно.",
        "connection_not_allowed",
        422,
      );
    const device = "DEMO-" + reference.toUpperCase();
    if (this.nodes.some((n) => n.syncthing_device_id === device))
      throw new ProviderError(
        "Устройство уже зарегистрировано.",
        "connection_already_registered",
        409,
      );
    const now = new Date().toISOString();
    const node: Node = {
      id: crypto.randomUUID(),
      display_name: name,
      enabled: true,
      allow_commands: source.allow_commands,
      syncthing_device_id: device,
      api_status: "ok",
      last_seen_at: now,
      last_checked_at: now,
      is_stale: false,
      created_at: now,
      updated_at: now,
    };
    this.nodes.push(node);
    this.folders.push({
      ...this.folders[0],
      id: crypto.randomUUID(),
      node_id: node.id,
      actual_paused: false,
      config_observed_at: now,
      desired_paused: null,
      active_rule_id: null,
      is_stale: false,
    });
    return clone(node);
  }
  async changeNode(id: string, change: NodeChange) {
    const node = this.nodes.find((n) => n.id === id);
    if (!node)
      throw new ProviderError("Устройство не найдено.", "node_not_found", 404);
    Object.assign(node, change, { updated_at: new Date().toISOString() });
    if ("enabled" in change) {
      node.is_stale = !change.enabled;
      node.api_status = change.enabled ? "ok" : "unknown";
      if (change.enabled)
        node.last_seen_at = node.last_checked_at = node.updated_at;
      for (const folder of this.folders.filter((f) => f.node_id === id))
        folder.is_stale = !change.enabled;
    }
    return clone(node);
  }
  async listNodes() {
    return clone(this.nodes);
  }
  async listFolders(id: string) {
    return clone(this.folders.filter((folder) => folder.node_id === id));
  }
  async getTopology(source: TopologySource) {
    const anchor = this.folders.find(
      (f) => f.node_id === source.node_id && f.id === source.id,
    );
    if (!anchor)
      throw new ProviderError("Папка не найдена.", "folder_not_found", 404);
    // В демонстрации все регистрации подключены к одной общей папке.
    const copies = [anchor, ...this.folders.filter((f) => f !== anchor)];
    const participants = copies.map((f): FolderParticipant => {
      const node = this.nodes.find((n) => n.id === f.node_id)!;
      const current =
        node.enabled && !node.is_stale && !f.is_stale && f.present;
      const relationship =
        f === anchor
          ? "anchor"
          : current && !anchor.is_stale
            ? "confirmed"
            : "incomplete";
      const canResume =
        current &&
        node.allow_commands &&
        !f.active_rule_id &&
        relationship !== "incomplete" &&
        !this.executions.some(
          (a) => a.folder_id === f.id && a.status === "pending",
        );
      return {
        relationship,
        node_id: node.id,
        folder_id: f.id,
        device_id: node.syncthing_device_id,
        display_name: node.display_name,
        mode: f.config_observed_at ? "sendreceive" : null,
        present: f.present,
        api_status: node.api_status,
        topology_observed_at: f.config_observed_at,
        observation_age_seconds: null,
        is_stale: !current,
        actual_paused: f.actual_paused,
        config_observed_at: f.config_observed_at,
        runtime_observed_at: f.runtime_observed_at,
        runtime_state: current ? f.runtime_state : null,
        runtime_error_code: null,
        need_bytes: current ? f.need_bytes : null,
        pull_errors: current ? f.pull_errors : null,
        allowed_actions: canResume ? ["resume"] : [],
        files_available: false,
      };
    });
    return {
      node_id: anchor.node_id,
      folder_id: anchor.id,
      syncthing_folder_id: anchor.syncthing_folder_id,
      label: anchor.label,
      participants,
    };
  }
  async listRules() {
    const now = Date.now();
    return this.rules.map((rule) => ({
      ...clone(rule),
      pause_override: rule.enabled && Date.parse(rule.pause_override?.expires_at ?? "") > now
        ? clone(rule.pause_override)
        : undefined,
    }));
  }
  async listExecutions(query: ExecutionQuery = {}): Promise<Page<Execution>> {
    const { limit = 20, offset = 0 } = query;
    const items = this.executions.filter(
      (item) =>
        (!query.status || item.status === query.status) &&
        (!query.folder_id || item.folder_id === query.folder_id) &&
        (!query.source || item.source === query.source) &&
        (!query.node_id || item.node_id === query.node_id) &&
        (!query.from || item.created_at >= query.from) &&
        (!query.to || item.created_at < query.to),
    );
    return clone({
      items: items.slice(offset, offset + limit),
      total: items.length,
      limit,
      offset,
    });
  }
  async getExecution(id: string) {
    const item = this.executions.find((value) => value.id === id);
    if (!item) throw new ProviderError("Попытка не найдена");
    const folder = this.folders.find((value) => value.id === item.folder_id);
    if (item.manual_mode && item.status === "pending" && folder) {
      const now = new Date().toISOString();
      if (item.override_expires_at && item.override_expires_at <= now) {
        item.status = "cancelled";
        item.error_code = "override_expired";
      } else if (folder.actual_paused === item.desired_paused) {
        item.status = "cancelled";
        item.error_code = "already_satisfied";
      } else {
        folder.actual_paused = item.desired_paused;
        folder.config_observed_at = now;
        item.status = "applied";
        item.sent_at = now;
        item.verified_at = now;
        item.observed_paused = folder.actual_paused;
        item.restart_required = false;
      }
      item.completed_at = now;
    }
    return clone(item);
  }
  async listEvents(query: EventQuery = {}): Promise<Page<SyncEvent>> {
    const { limit = 20, offset = 0 } = query;
    const items = this.events.filter(
      (item) =>
        (!query.node_id || item.node_id === query.node_id) &&
        (!query.folder_id || item.folder_id === query.folder_id) &&
        (!query.from || item.received_at >= query.from) &&
        (!query.to || item.received_at < query.to),
    );
    return clone({
      items: items.slice(offset, offset + limit),
      total: items.length,
      limit,
      offset,
    });
  }
  async analytics(query: AnalyticsQuery = {}): Promise<AnalyticsSummary> {
    const dayMs = 86_400_000;
    const now = Date.now();
    const from = query.from || new Date(now - dayMs).toISOString();
    const to = query.to || new Date(now).toISOString();
    const start = Date.parse(from);
    const end = Date.parse(to);
    if (!(end > start && end - start <= 31 * dayMs)) {
      throw new ProviderError(
        "Некорректный период аналитики.",
        "invalid_period",
        422,
      );
    }
    const attempts = this.executions.filter(
      (attempt) =>
        (!query.node_id || attempt.node_id === query.node_id) &&
        (!query.source || attempt.source === query.source),
    );
    const metrics = (from: number, to: number) => {
      const within = (value: string | null) => {
        if (value === null) return false;
        const time = Date.parse(value);
        return time >= from && time < to;
      };
      const counts = {
        applied: 0,
        failed: 0,
        unknown: 0,
        cancelled: 0,
        pending: 0,
      };
      for (const attempt of attempts) {
        if (
          within(
            attempt.status === "pending"
              ? attempt.created_at
              : attempt.completed_at,
          )
        ) {
          counts[attempt.status] += 1;
        }
      }
      const { applied, failed, unknown, cancelled, pending } = counts;
      const probes = this.nodes.filter(
        (node) =>
          (!query.node_id || node.id === query.node_id) &&
          within(node.last_checked_at),
      );
      const successful = probes.filter(
        (node) => node.api_status === "ok",
      ).length;
      return {
        commands: {
          applied,
          failed,
          unknown,
          cancelled,
          pending_created: pending,
          success_ratio: applied + failed ? applied / (applied + failed) : null,
        },
        api_checks: {
          successful_checks: successful,
          total_checks: probes.length,
          success_ratio: probes.length ? successful / probes.length : null,
        },
      };
    };
    const daily: AnalyticsSummary["daily"] = [];
    for (let day = Math.floor(start / dayMs) * dayMs; day < end; day += dayMs) {
      daily.push({
        date: new Date(day).toISOString().slice(0, 10),
        ...metrics(Math.max(day, start), Math.min(day + dayMs, end)),
      });
    }
    return {
      from,
      to,
      node_id: query.node_id ?? null,
      source: query.source ?? null,
      ...metrics(start, end),
      daily,
    };
  }
  private syncFolder(id: string) {
    const folder = this.folders.find((item) => item.id === id),
      rule = this.rules.find((item) => item.folder_id === id && item.enabled);
    if (folder) {
      folder.active_rule_id = rule?.id ?? null;
      folder.desired_paused = rule ? true : null;
    }
  }
  private assertActive(input: RuleInput, except?: string) {
    if (
      input.enabled &&
      this.rules.some(
        (rule) =>
          rule.folder_id === input.folder_id &&
          rule.enabled &&
          rule.id !== except,
      )
    )
      throw new ProviderError(
        "У папки уже есть активное правило.",
        "active_rule_conflict",
        409,
      );
  }
  async createRule(input: RuleInput) {
    this.assertActive(input);
    const rule = {
      ...clone(input),
      id: crypto.randomUUID(),
      version: 1,
      created_at: this.now,
      updated_at: this.now,
    };
    this.rules.push(rule);
    this.syncFolder(rule.folder_id);
    return clone(rule);
  }
  async updateRule(rule: Rule, input: RuleInput) {
    const current = this.rules.find((item) => item.id === rule.id);
    if (!current || current.version !== rule.version)
      throw new ProviderError("Правило уже изменено.", "version_conflict", 409);
    this.assertActive(input, rule.id);
    Object.assign(current, clone(input), {
      version: current.version + 1,
      updated_at: this.now,
      pause_override: undefined,
    });
    this.syncFolder(current.folder_id);
    return clone(current);
  }
  setRuleEnabled(rule: Rule, enabled: boolean) {
    return this.updateRule(rule, { ...rule, enabled });
  }
  async deleteRule(rule: Rule) {
    const current = this.rules.find((item) => item.id === rule.id);
    if (!current || current.version !== rule.version)
      throw new ProviderError("Правило уже изменено.", "version_conflict", 409);
    this.rules = this.rules.filter((item) => item.id !== rule.id);
    this.syncFolder(rule.folder_id);
  }
  manualRequestState(): "idle" {
    return "idle";
  }
  subscribeManualRequests() {
    return () => {};
  }
  async retryManual(): Promise<Execution> {
    throw new ProviderError("Исходный запрос недоступен для повтора.", "manual_retry_unavailable", 409);
  }
  async requestManual(command: ManualPause) {
    const folder = this.folders.find((f) => f.id === command.folder_id && f.present);
    if (!folder)
      throw new ProviderError("Папка не найдена.", "folder_not_found", 404);
    const node = this.nodes.find((item) => item.id === folder.node_id);
    if (!node?.enabled || !node.allow_commands)
      throw new ProviderError("Для узла доступно только наблюдение.", "commands_disabled", 403);
    const rule = this.rules.find((item) => item.folder_id === folder.id && item.enabled);
    if (command.mode === "set" && rule)
      throw new ProviderError("Папкой управляет правило.", "operation_in_progress", 409);
    if (command.mode !== "set" &&
        (rule?.id !== command.rule_id || rule.version !== command.expected_version))
      throw new ProviderError("Правило уже изменилось.", "version_conflict", 409);
    const now = new Date().toISOString();
    if (command.mode === "override" && Date.parse(command.expires_at) <= Date.parse(now))
      throw new ProviderError("Укажите время окончания в будущем.", "invalid_expiry", 422);
    const execution: Execution = {
      id: crypto.randomUUID(),
      node_id: folder.node_id,
      folder_id: folder.id,
      source: "manual",
      rule_id: null,
      rule_version: null,
      desired_paused: command.desired_paused,
      manual_mode: command.mode,
      override_expires_at: command.mode === "override" ? command.expires_at : undefined,
      status: "pending",
      observed_paused: null,
      restart_required: null,
      created_at: now,
      completed_at: null,
      error_code: null,
    };
    if (rule && command.mode !== "set") {
      rule.version++;
      rule.updated_at = now;
      rule.enabled = command.mode === "override";
      rule.pause_override = command.mode === "override"
        ? {
            execution_id: execution.id,
            desired_paused: command.desired_paused,
            starts_at: now,
            expires_at: command.expires_at,
          }
        : undefined;
      this.syncFolder(folder.id);
    }
    this.executions.unshift(execution);
    return clone(execution);
  }

  resume(folderId: string) {
    return this.requestManual({ folder_id: folderId, mode: "set", desired_paused: false });
  }
}
