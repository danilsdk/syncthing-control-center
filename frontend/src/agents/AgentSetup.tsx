import { useCallback, useEffect, useState, type FormEvent } from "react";
import type { ApiProvider } from "../provider";
import type { AgentFolderPolicy, AgentInvitation, DeviceAgent } from "../types";
import { Badge, formatTime, ResourceNotice, useResource, type OnFailure } from "../ui";
import "../storage/storage.css";

const statusLabels: Record<DeviceAgent["status"], string> = {
  invited: "Ожидает подключения",
  pending: "Ожидает подтверждения",
  expired: "Срок приглашения истёк",
  online: "Служба на связи",
  offline: "Нет связи со службой",
  revoked: "Подключение отозвано",
};

export function AgentSetup({ provider, onFailure }: { provider: ApiProvider; onFailure: OnFailure }) {
  if (provider.desktop) return provider.hasLocalSetup() ? (
    <section className="panel storage-panel">
      <h2>Подключение компьютера</h2>
      <p>Откройте SCC на втором компьютере в той же сети и сверьте коды.</p>
      <a className="btn primary" href="/setup/">Открыть мастер подключения</a>
    </section>
  ) : null;
  return <ServerAgentSetup provider={provider} onFailure={onFailure} />;
}

function ServerAgentSetup({ provider, onFailure }: { provider: ApiProvider; onFailure: OnFailure }) {
  const [creating, setCreating] = useState(false);
  const [invitation, setInvitation] = useState<AgentInvitation>();
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  const load = useCallback((signal: AbortSignal) => provider.listAgents(signal), [provider]);
  const agents = useResource(load, revision, onFailure, true);
  useEffect(() => {
    if (agents.loading) return;
    const timer = setTimeout(refresh, 4000);
    return () => clearTimeout(timer);
  }, [agents.loading, refresh]);
  const inviteStatus = agents.data?.find((agent) => agent.agent_id === invitation?.agent_id)?.status;
  useEffect(() => {
    if (!invitation) return;
    if (inviteStatus && inviteStatus !== "invited") {
      setInvitation(undefined);
      return;
    }
    const timer = setTimeout(() => {
      setInvitation(undefined);
      refresh();
    }, Math.max(0, Date.parse(invitation.expires_at) - Date.now()));
    return () => clearTimeout(timer);
  }, [invitation, inviteStatus, refresh]);

  return (
    <section className="panel storage-panel">
      <h2>Подключение локальной службы</h2>
      <p>Локальная служба SCC на Windows или macOS подтверждает файлы на устройстве. Для телефона доступно наблюдение Syncthing, когда оно получено, и работа с файлами через браузер при доступном источнике.</p>
      {!creating && (
        <button type="button" className="btn primary" onClick={() => setCreating(true)}>
          Создать приглашение
        </button>
      )}
      {creating && (
        <InviteForm provider={provider} onFailure={onFailure} onClose={() => setCreating(false)}
          onInvite={(result) => {
            setInvitation(result);
            setCreating(false);
            refresh();
          }} />
      )}
      {invitation && (!inviteStatus || inviteStatus === "invited") && (
        <div className="file-scope">
          <h3>Одноразовое приглашение</h3>
          <p>Передайте ID регистрации и секрет владельцу компьютера через доверенный канал. После использования или истечения срока секрет исчезнет.</p>
          <label>ID регистрации <input readOnly value={invitation.agent_id} /></label>
          <label>Одноразовый секрет <input readOnly autoComplete="off" value={invitation.invitation} /></label>
          <p>Действует до {formatTime(invitation.expires_at, "medium")}.</p>
          <p>На компьютере запустите <code>python -m agent claim &lt;ID регистрации&gt; --center &lt;адрес панели&gt; --watch &lt;Folder ID&gt;</code> и введите секрет в терминале. Адрес панели <code>{window.location.origin}</code>.</p>
        </div>
      )}
      <ResourceNotice resource={agents} onRetry={refresh} />
      {agents.data?.length === 0 && <p>Локальные службы ещё не подключены.</p>}
      {agents.data?.map((agent) => (
        <AgentRow key={agent.agent_id} agent={agent} provider={provider} onFailure={onFailure}
          refresh={refresh} onRevoke={() => {
            if (invitation?.agent_id === agent.agent_id) setInvitation(undefined);
          }} />
      ))}
    </section>
  );
}

function InviteForm({ provider, onFailure, onInvite, onClose }: {
  provider: ApiProvider;
  onFailure: OnFailure;
  onInvite: (invitation: AgentInvitation) => void;
  onClose: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const data = new FormData(event.currentTarget);
    const folderIds = [...new Set(String(data.get("folders")).split(/\r?\n/).filter((value) => value.trim()))];
    if (!folderIds.length || folderIds.length > 100 || folderIds.some((id) => id.length > 255 || /[\x00-\x1f\x7f]/.test(id))) {
      setError("Укажите от 1 до 100 допустимых Folder ID, каждый с новой строки.");
      return;
    }
    const folders: AgentFolderPolicy[] = folderIds.map((folder_id) => ({
      folder_id,
      allow_files: data.has("allow-files"),
      allow_pause: false,
    }));
    setError("");
    setBusy(true);
    try {
      onInvite(await provider.inviteAgent({
        display_name: String(data.get("name")).trim(),
        device_id: String(data.get("device")).trim().toUpperCase(),
        folders,
      }));
    } catch (reason) {
      onFailure(reason);
      setError(reason instanceof Error ? reason.message : "Не удалось создать приглашение.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="device-form" onSubmit={(event) => void submit(event)}>
      <fieldset disabled={busy} className="storage-fields">
        <legend>Данные приглашения</legend>
        <label>Имя компьютера <input name="name" required maxLength={80} /></label>
        <label>Syncthing Device ID
          <input name="device" required pattern="[A-Za-z2-7]{7}(?:-[A-Za-z2-7]{7}){7}" autoComplete="off" spellCheck={false} />
        </label>
        <label>Folder ID, по одному на строку <textarea name="folders" rows={3} required /></label>
        <label className="file-consent"><input name="allow-files" type="checkbox" /> Разрешить передачу и сверку файлов в этих папках</label>
        <div className="file-queue-actions">
          <button type="submit" className="btn primary">Выпустить приглашение</button>
          <button type="button" className="btn" onClick={onClose}>Отмена</button>
        </div>
      </fieldset>
      {error && <p role="alert">{error}</p>}
    </form>
  );
}

function AgentRow({ agent, provider, onFailure, refresh, onRevoke }: {
  agent: DeviceAgent;
  provider: ApiProvider;
  onFailure: OnFailure;
  refresh: () => void;
  onRevoke: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [entered, setEntered] = useState("");
  const [revoking, setRevoking] = useState(false);
  const [error, setError] = useState("");
  const expired = (agent.status === "pending" || agent.status === "invited") &&
    Date.now() >= Date.parse(agent.expires_at);
  const status = expired ? "expired" : agent.status;
  const fingerprint = entered.trim().toLowerCase();
  const matches = !!agent.fingerprint && fingerprint === agent.fingerprint;

  async function act(revoke: boolean) {
    if (busy || (!revoke && (status !== "pending" || !matches))) return;
    setBusy(true);
    setError("");
    try {
      if (revoke) {
        await provider.revokeAgent(agent.agent_id);
        setRevoking(false);
        onRevoke();
      } else {
        await provider.confirmAgent(agent.agent_id, fingerprint);
        setEntered("");
      }
    } catch (reason) {
      onFailure(reason);
      setError(reason instanceof Error ? reason.message : "Не удалось изменить регистрацию.");
    } finally {
      setBusy(false);
      refresh();
    }
  }

  return (
    <article className="device-row" aria-label={agent.display_name}>
      <h3>{agent.display_name}</h3>
      <Badge value={status === "pending" ? "pending" : status === "online" && agent.observation_fresh ? "ok" : status === "offline" ? "stale" : status} label={statusLabels[status]} />
      <p><code>{agent.device_id}</code></p>
      <ul>{agent.folders.map((folder) => (
        <li key={folder.folder_id}>{folder.folder_id} · {folder.allow_files ? "Файловый доступ разрешён" : "Наблюдение"}</li>
      ))}</ul>
      {agent.last_contact_at && <p>Последняя связь {formatTime(agent.last_contact_at, "medium")}</p>}
      {status === "online" && !agent.observation_fresh && <p>Свежего наблюдения Syncthing нет.</p>}
      {(status === "invited" || status === "pending") && <p>Действует до {formatTime(agent.expires_at, "medium")}.</p>}
      {status === "pending" && !revoking && (
        <form className="storage-fields" onSubmit={(event) => { event.preventDefault(); void act(false); }}>
          <p>Отпечаток заявки <code>{agent.fingerprint}</code>. Сверьте его с терминалом владельца устройства.</p>
          <label>Отпечаток с компьютера
            <input value={entered} onChange={(event) => setEntered(event.target.value)} maxLength={16} autoComplete="off" />
          </label>
          <button type="submit" className="btn primary" disabled={busy || !matches}>Подтвердить подключение</button>
        </form>
      )}
      {status !== "revoked" && (revoking ? (
        <div>
          <p>Отзыв блокирует новые операции службы. Уже полученные файлы останутся на устройствах.</p>
          <div className="file-queue-actions">
            <button type="button" className="btn" disabled={busy} onClick={() => void act(true)}>Подтвердить отзыв</button>
            <button type="button" className="btn" disabled={busy} onClick={() => setRevoking(false)}>Отмена</button>
          </div>
        </div>
      ) : <button type="button" className="btn" disabled={busy} onClick={() => setRevoking(true)}>Отозвать</button>)}
      {error && <p role="alert">{error}</p>}
    </article>
  );
}
