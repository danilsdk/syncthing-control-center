export type DataMode = "mock" | "api";

export type ApiStatus =
  | "unknown"
  | "ok"
  | "unreachable"
  | "auth_error"
  | "invalid_response"
  | "identity_mismatch";
export type ExecutionStatus =
  | "pending"
  | "applied"
  | "failed"
  | "unknown"
  | "cancelled";

export interface Session {
  user: { id: string; login: string; role?: "administrator" | "operator" };
  csrf_token: string;
  expires_at: string;
}

export interface FolderPermissions {
  view_status: boolean;
  read_files: boolean;
  upload_files: boolean;
  manage_folder: boolean;
}

export interface ObserverAccount {
  id: string;
  login: string;
  is_active: boolean;
}

export interface ObserverReview {
  account: ObserverAccount;
  assignments: {
    folder_id: string;
    label: string;
    device: string;
    permissions: FolderPermissions;
  }[];
}

export interface ScopedFolder {
  id: string;
  node_id: string;
  label: string;
  present: boolean | null;
  actual_paused: boolean | null;
  config_observed_at: string | null;
  runtime_state: string | null;
  runtime_observed_at: string | null;
  permissions: FolderPermissions;
}

export interface NotificationSettings {
  enabled: boolean;
  delay_seconds: number;
}

export interface NotificationReceipt {
  id: string;
  kind: "test" | "delivery_delayed" | "delivery_recovered";
  state: "pending" | "sent" | "cancelled" | "failed";
  attempts: number;
  created_at: string;
  finished_at: string | null;
}

export interface DeliveryAlert {
  id: string;
  version_id?: string | null;
  original_result?: DeliveryVersion["original_result"];
  detail?: "mismatch" | "changing" | "access" | "scan" | "source_stale" | null;
  overdue?: boolean;
  device_id: string | null;
  device_name: string | null;
  state: "delayed" | "at_risk" | "planned" | "unknown";
  reason: "offline" | "source_offline" | "paused" | "scheduled_pause" | "waiting" | "unknown" | "evidence_unavailable";
  elapsed_seconds: number | null;
  deadline_at: string | null;
}

export interface FolderAlerts {
  desktop_enabled?: boolean | null;
  folder_id: string;
  items: DeliveryAlert[];
  journal: NotificationReceipt[];
}

export interface Connection {
  connection_ref: string;
  display_name: string;
  allow_commands?: boolean;
}

export type NodeChange = { display_name: string } | { enabled: boolean };

export interface Node {
  via_agent?: boolean;
  allow_commands?: boolean;
  id: string;
  display_name: string;
  enabled: boolean;
  syncthing_device_id: string | null;
  api_status: ApiStatus;
  last_checked_at: string | null;
  last_seen_at: string | null;
  is_stale: boolean;
  created_at: string;
  updated_at: string;
}

export interface Folder {
  agent_access?: {
    agent_id: string;
    can_pause: boolean;
    can_verify_files: boolean;
    can_transfer_files: boolean;
  } | null;
  id: string;
  node_id: string;
  syncthing_folder_id: string;
  label: string;
  present: boolean;
  actual_paused: boolean | null;
  config_observed_at: string | null;
  runtime_state: string | null;
  runtime_observed_at: string | null;
  need_bytes: number | null;
  pull_errors: number | null;
  desired_paused: boolean | null;
  active_rule_id: string | null;
  is_stale: boolean;
}

export interface FolderParticipant {
  relationship: "anchor" | "confirmed" | "incomplete" | "ambiguous";
  device_id: string | null;
  node_id: string | null;
  folder_id: string | null;
  display_name: string | null;
  mode: "sendreceive" | "sendonly" | "receiveonly" | "receiveencrypted" | null;
  present: boolean | null;
  api_status: ApiStatus | null;
  topology_observed_at: string | null;
  observation_age_seconds: number | null;
  is_stale: boolean;
  actual_paused: boolean | null;
  config_observed_at: string | null;
  runtime_observed_at: string | null;
  runtime_state: string | null;
  need_bytes: number | null;
  pull_errors: number | null;
  runtime_error_code: string | null;
  allowed_actions: "resume"[];
  files_available: boolean;
}

export type TopologySource = Pick<
  Folder,
  "node_id" | "id" | "syncthing_folder_id"
>;

export interface FolderTopology {
  node_id: string;
  folder_id: string;
  syncthing_folder_id: string;
  label: string;
  participants: FolderParticipant[];
}

export interface AgentFolderPolicy {
  folder_id: string;
  allow_pause: boolean;
  allow_files: boolean;
}

export interface AgentInvitationRequest {
  display_name: string;
  device_id: string;
  folders: AgentFolderPolicy[];
}

export interface AgentInvitation {
  agent_id: string;
  invitation: string;
  expires_at: string;
}

export interface LocalInvitation {
  codes: string[];
  expires: number;
  proof: string | null;
  approved: boolean;
  unavailable: boolean;
}

export interface DeviceAgent extends AgentInvitationRequest {
  node_id?: string | null;
  requires_node_selection?: boolean;
  agent_id: string;
  status: "invited" | "pending" | "expired" | "offline" | "online" | "revoked";
  fingerprint: string | null;
  expires_at: string;
  last_contact_at: string | null;
  last_observed_at: string | null;
  observation_fresh: boolean;
  error: string | null;
  observation: {
    folders: { folder_id: string; can_verify_files: boolean; can_transfer_files: boolean }[];
  } | null;
}

export type StorageMode = "server_copy" | "device_only";

export interface StorageMember {
  agent_id: string;
  browser_origin: string | null;
}

export interface StorageSettings {
  mode: StorageMode;
  revision: number;
  server_copy_configured: boolean;
  must_detach_server_copy: boolean;
  source_agent_id: string | null;
  members: StorageMember[];
}

export interface StorageChange {
  mode: StorageMode;
  expected_revision: number;
  confirm: true;
  source_agent_id: string | null;
  members: StorageMember[];
}

export interface TransferTicket {
  version_id: string;
  device_id: string;
  browser_origin: string;
  method: "PUT" | "GET";
  ticket: string;
  expires_at: string;
}

export interface ContentCheck {
  checked_at: string;
  verified_at: string | null;
  result: "match" | "mismatch" | "unavailable";
  current: boolean;
}

export type DeliveryEvidence = "syncthing" | "device_bytes";

export interface DirectControlRule {
  revision: number;
  storage_revision: number;
  required_device_ids: string[];
  minutes: number | null;
}

export interface InventoryView {
  devices: {
    agent_id: string;
    status: "initial" | "complete" | "settling" | "unavailable" | "limit" | "unknown";
    observed_at: string | null;
    pending: string[];
  }[];
  conflicts: string[];
}

export interface DeliveryPolicy {
  required_device_ids: string[];
  deadline_at: string | null;
  required_evidence: DeliveryEvidence;
}

export interface DeliveryRecipient {
  device_id: string;
  state: "waiting" | "available" | "paused" | "offline" | "stale";
  required: boolean;
  observed_at: string;
  confirmed_at: string | null;
  evidence: "syncthing" | null;
  content_check?: ContentCheck | null;
}

export interface DeliveryRevision extends DeliveryPolicy {
  revision: number;
  origin: "manual" | "rule" | "legacy";
  author_id: string | null;
  recorded_at: string | null;
  rule_revision: number | null;
}

export interface DeliverySummary {
  due: number;
  met: number;
  missed: number;
  unknown: number;
  on_time_ratio: number | null;
}

export interface DeliveryVersion {
  history_complete?: boolean;
  policy_revisions?: DeliveryRevision[];
  original_result?: {
    revision: number;
    deadline_at: string;
    status: "pending" | "met" | "missed" | "unknown";
  } | null;
  id: string;
  previous_id: string | null;
  filename: string;
  size: number;
  sha256: string;
  source: "web" | "local";
  discovered_at: string;
  ended_at: string | null;
  deadline_at: string | null;
  deadline_missed: boolean;
  required_evidence: DeliveryEvidence;
  evidence_supported: boolean;
  recipients: DeliveryRecipient[];
}

export interface Rule {
  id: string;
  folder_id: string;
  timezone: string;
  days_of_week: number[];
  start_time: string;
  end_time: string;
  enabled: boolean;
  version: number;
  created_at: string;
  updated_at: string;
  pause_override?: {
    execution_id: string;
    desired_paused: boolean;
    starts_at: string;
    expires_at: string;
  };
}

type PauseGoal = { folder_id: string; desired_paused: boolean };
type VersionedPauseGoal = PauseGoal & {
  rule_id: string;
  expected_version: number;
};
export type ManualPause =
  | (PauseGoal & { mode: "set" })
  | (VersionedPauseGoal & { mode: "disable_rule" })
  | (VersionedPauseGoal & { mode: "override"; expires_at: string });

export type ManualRequestState = "idle" | "sending" | "unconfirmed";

export interface Execution {
  id: string;
  node_id: string;
  folder_id: string;
  source: "rule" | "manual";
  rule_id: string | null;
  rule_version: number | null;
  desired_paused: boolean;
  status: ExecutionStatus;
  observed_paused: boolean | null;
  restart_required: boolean | null;
  created_at: string;
  sent_at?: string | null;
  verified_at?: string | null;
  completed_at: string | null;
  error_code: string | null;
  manual_mode?: ManualPause["mode"];
  override_expires_at?: string;
}

export interface SyncEvent {
  id: string;
  node_id: string;
  folder_id: string | null;
  kind: "source" | "gap" | "restart";
  event_type: string;
  occurred_at: string | null;
  received_at: string;
  payload_summary: { from_id?: number; to_id?: number; state?: string };
}

export interface Metrics {
  applied: number;
  failed: number;
  unknown: number;
  cancelled: number;
  pending_created: number;
  success_ratio: number | null;
}

export interface AnalyticsSummary {
  from: string;
  to: string;
  node_id: string | null;
  source: Execution["source"] | null;
  commands: Metrics;
  api_checks: ApiMetrics;
  daily: {
    date: string;
    commands: Metrics;
    api_checks: ApiMetrics;
  }[];
}

export interface ApiMetrics {
  successful_checks: number;
  total_checks: number;
  success_ratio: number | null;
}

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface RuleInput {
  folder_id: string;
  timezone: string;
  days_of_week: number[];
  start_time: string;
  end_time: string;
  enabled: boolean;
}

export interface Provider {
  readonly mode: DataMode;
  currentSession(): Promise<Session>;
  login(login: string, password: string): Promise<Session>;
  logout(): Promise<void>;
  listNodes(): Promise<Node[]>;
  listConnections(): Promise<Connection[]>;
  registerNode(reference: string, name: string): Promise<Node>;
  changeNode(id: string, change: NodeChange): Promise<Node>;
  listPeerIds(
    folders: Pick<Folder, "node_id" | "id">[],
    signal?: AbortSignal,
  ): Promise<string[]>;
  getTopology(folder: TopologySource): Promise<FolderTopology>;
  listFolders(nodeId: string): Promise<Folder[]>;
  listRules(): Promise<Rule[]>;
  createRule(input: RuleInput): Promise<Rule>;
  setRuleEnabled(rule: Rule, enabled: boolean): Promise<Rule>;
  updateRule(rule: Rule, input: RuleInput): Promise<Rule>;
  deleteRule(rule: Rule): Promise<void>;
  listExecutions(query?: ExecutionQuery): Promise<Page<Execution>>;
  listEvents(query?: EventQuery): Promise<Page<SyncEvent>>;
  getExecution(id: string): Promise<Execution>;
  analytics(query?: AnalyticsQuery): Promise<AnalyticsSummary>;
  manualRequestState(folderId: string): ManualRequestState;
  subscribeManualRequests(listener: () => void): () => void;
  requestManual(command: ManualPause): Promise<Execution>;
  retryManual(folderId: string): Promise<Execution>;
  resume(folderId: string): Promise<Execution>;
}

export class ProviderError extends Error {
  readonly code: string;
  readonly status: number;

  constructor(message: string, code = "request_failed", status = 0) {
    super(message);
    this.name = "ProviderError";
    this.code = code;
    this.status = status;
  }
}

interface HistoryQuery {
  limit?: number;
  offset?: number;
  from?: string;
  to?: string;
  node_id?: string;
}

export type AnalyticsQuery = Pick<HistoryQuery, "from" | "to" | "node_id"> & {
  source?: Execution["source"];
};

export interface ExecutionQuery extends HistoryQuery {
  folder_id?: string;
  source?: "rule" | "manual";
  status?: ExecutionStatus | "";
}

export interface EventQuery extends HistoryQuery {
  folder_id?: string;
}
