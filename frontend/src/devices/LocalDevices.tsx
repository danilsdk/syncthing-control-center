import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import type { WorkspaceData } from "../folders";
import type { ApiProvider } from "../provider";
import type { DeviceAgent, Node } from "../types";
import { formatTime, ResourceNotice, useResource, type OnFailure } from "../ui";
import { Invitation } from "./LocalInvitation";
import "./local.css";

type Actions = { provider: ApiProvider; refresh: () => void; onFailure: OnFailure };
type Props = WorkspaceData & {
  provider: ApiProvider;
  renderNode: (node: Node, service?: ReactNode) => ReactNode;
};

function Service({ agent, provider, refresh, onFailure, candidates }: Actions & {
  agent: DeviceAgent;
  candidates?: Node[];
}) {
  const [confirming, setConfirming] = useState(false);
  const [selected, setSelected] = useState("");
  useEffect(() => {
    setSelected("");
    setConfirming(false);
  }, [agent.agent_id, agent.fingerprint]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const matched = candidates?.find(n => n.id === selected);
  const online = agent.status === "online";
  const fresh = online && agent.observation_fresh && !agent.error;
  const permitsFiles = agent.folders.some(folder => folder.allow_files);
  const source = fresh && agent.observation?.folders.some(folder =>
    folder.can_transfer_files && agent.folders.some(item =>
      item.folder_id === folder.folder_id && item.allow_files));
  async function change(revoke: boolean) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      let result: DeviceAgent;
      if (revoke) {
        result = await provider.revokeAgent(agent.agent_id);
      } else {
        if (!matched || !agent.fingerprint) return;
        result = await provider.confirmAgent(agent.agent_id, agent.fingerprint, matched.id);
      }
      if (result.agent_id !== agent.agent_id || (revoke
        ? result.status !== "revoked"
        : result.node_id !== selected || result.requires_node_selection)) {
        throw new Error("Unconfirmed registration change");
      }
      setConfirming(false);
    } catch (reason) {
      onFailure(reason);
      setError("Изменение не подтверждено. Проверьте связь со службой и повторите.");
    } finally {
      setBusy(false);
      refresh();
    }
  }
  return (
    <div className="local-service">
      <dl>
        <div><dt>Служба SCC</dt><dd>{online ? "На связи" : "Нет связи"}</dd></div>
        <div><dt>Syncthing</dt><dd>{agent.error ? "Ошибка наблюдения" : fresh ? "Статус получен" : "Нет свежих данных"}</dd></div>
        <div><dt>Веб-передача</dt><dd>{!permitsFiles ? "Отключена" : source
          ? "Источник есть, доступ проверяется при передаче" : "Доступность не подтверждена"}</dd></div>
      </dl>
      {candidates && !confirming && (
        <>
          <p>Выберите существующее устройство для этой службы. До выбора команды и файлы недоступны.</p>
          <label>Устройство в панели
            <select value={matched?.id ?? ""} onChange={event => setSelected(event.target.value)} disabled={busy}>
              <option value="">Выберите устройство</option>
              {candidates.map(node => (
                <option key={node.id} value={node.id}>{node.display_name} · {formatTime(node.created_at, "medium")}</option>
              ))}
            </select>
          </label>
          <button type="button" className="btn" disabled={busy || !matched || !agent.fingerprint}
            onClick={() => change(false)}>Связать с устройством</button>
        </>
      )}
      {confirming ? (
        <>
          <p>Служба перестанет отправлять данные в SCC. Файлы останутся на дисках. Отзыв не меняет настройки обмена Syncthing.</p>
          <div className="device-actions">
            <button type="button" className="btn" disabled={busy} onClick={() => change(true)}>Подтвердить отзыв</button>
            <button type="button" className="quiet" disabled={busy} onClick={() => setConfirming(false)}>Отмена</button>
          </div>
        </>
      ) : <button type="button" className="quiet" disabled={busy} onClick={() => setConfirming(true)}>Отозвать доступ службы</button>}
      {error && <p role="alert">{error}</p>}
    </div>
  );
}

export function LocalDevices({ provider, nodes, revision, onRefresh, onFailure, renderNode }: Props) {
  const [tick, setTick] = useState(0);
  const load = useCallback((signal: AbortSignal) => provider.listAgents(signal), [provider]);
  const agents = useResource(load, tick + revision, onFailure, true);
  const refresh = useCallback(() => setTick(value => value + 1), []);
  const previous = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (agents.loading) return;
    const timer = setTimeout(refresh, 4000);
    return () => clearTimeout(timer);
  }, [agents.loading, refresh]);
  useEffect(() => {
    if (!agents.data) return;
    const signature = JSON.stringify(agents.data.map(agent => [
      agent.agent_id, agent.node_id, agent.status, agent.observation_fresh,
      agent.observation?.folders.map(item => item.folder_id),
    ]));
    if (previous.current !== undefined && previous.current !== signature) onRefresh();
    previous.current = signature;
  }, [agents.data, onRefresh]);

  const rows = agents.data ?? [];
  const active = rows.filter(a => a.status === "online" || a.status === "offline");
  const controls = { provider, onFailure, refresh };
  return (
    <div className="device-layout">
      <section className="device-list">
        <Invitation {...controls} />
        <ResourceNotice resource={agents} onRetry={refresh} />
        {active.filter(a => a.requires_node_selection).map(agent => (
          <article className="device-row" key={agent.agent_id}>
            <h2>{agent.display_name}</h2>
            <Service {...controls} agent={agent}
              candidates={nodes.filter(n => n.syncthing_device_id === agent.device_id)} />
          </article>
        ))}
        {nodes.map(node => {
          const services = active.filter(a =>
            a.node_id === node.id && !a.requires_node_selection &&
            a.device_id === node.syncthing_device_id);
          const revoked = rows.some(a => a.node_id === node.id && a.status === "revoked");
          return renderNode(node, services.length
            ? services.map(agent => <Service key={agent.agent_id} {...controls} agent={agent} />)
            : revoked ? <p>Доступ службы отозван. Файлы и настройки Syncthing не меняются.</p>
            : node.via_agent ? <p>Свежих сведений о службе нет.</p> : null);
        })}
        {nodes.length === 0 && !agents.loading && !agents.error && !active.length &&
          <p>Добавьте компьютер в этой сети. После подтверждения здесь появятся его папки.</p>}
      </section>
      <aside className="device-note">
        <h2>Подготовьте второй компьютер</h2>
        <p>Нужен полный комплект SCC. В Windows откройте SCC.cmd, на Mac с Apple Silicon — SCC.command.</p>
        <p>Приглашение даёт доступ к состоянию папок. Управление и передача файлов остаются отключёнными.</p>
        <a href="/setup/" className="text-link">Настройка локального Syncthing</a>
      </aside>
    </div>
  );
}
