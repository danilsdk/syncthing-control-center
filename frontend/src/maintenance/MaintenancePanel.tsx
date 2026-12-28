import { useEffect, useRef, useState } from "react";
import { Icon } from "../icons";
import { ApiProvider, isProviderError } from "../provider";
import type { Node } from "../types";
import { Badge, formatTime, type OnFailure, type Resource } from "../ui";
import { deviceStatus, type Maintenance } from "./contract";
import "./maintenance.css";

type Props = {
  provider: ApiProvider;
  revision: number;
  onFailure: OnFailure;
  nodes: Resource<Node[]>;
  refresh: () => void;
};

function failure(error: unknown) {
  if (isProviderError(error)) {
    if (error.code === "setup_required") return "Нет локальной сессии. Запустите SCC на компьютере центра и откройте панель из мастера.";
    if (error.status === 403) return "Доступ закрыт. Заново откройте SCC на компьютере центра и войдите как владелец.";
    if (error.status === 409) return "Центр ещё не готов. Проверьте запуск в мастере.";
    if (error.status === 503) return "Служба обслуживания недоступна. Проверьте базу и службы в мастере.";
    if (error.code === "network_error") return "Нет связи с мастером. Проверьте, запущен ли SCC.";
  }
  return "Не удалось проверить состояние центра.";
}

function copyTime(date: string | null | undefined) {
  return date === undefined ? "Ещё не создавалась" : date === null ? "Архив недоступен" : formatTime(date, "medium");
}

function Services({ data }: { data: Maintenance }) {
  return <>
    <section>
      <h3>Состав комплекта</h3>
      <dl>
        <div><dt>SCC</dt><dd>{data.version}</dd></div>
        <div><dt>PostgreSQL</dt><dd>{data.postgres}</dd></div>
        <div><dt>Syncthing</dt><dd>{data.bundled_syncthing ?? "Не входит в комплект"}</dd></div>
      </dl>
      <details className="build-id">
        <summary>Сборка · {data.build.slice(0, 12)}</summary>
        <code>{data.build}</code>
      </details>
    </section>
    <section>
      <h3>Службы центра</h3>
      <dl>
        {([
          ["База данных", data.database_ready],
          ["Расписания", data.worker_alive],
          ["Уведомления", data.alerts_alive],
        ] as const).map(([label, ready]) => (
          <div key={label}><dt>{label}</dt><dd>
            <Badge value={ready ? "ok" : "unreachable"} label={ready ? "Работает" : "Нет ответа"} />
          </dd></div>
        ))}
      </dl>
    </section>
  </>;
}

function Registry({ nodes }: { nodes: Resource<Node[]> }) {
  return <section>
    <h3>Устройства</h3>
    {nodes.error ? <p>Реестр недоступен</p> : nodes.loading || !nodes.data ? <p>Проверяем реестр…</p> :
      !nodes.data.length ? <p>Устройств в реестре пока нет</p> :
      <dl>{nodes.data.map(node => <div key={node.id}>
        <dt>{node.display_name}</dt><dd><Badge value={deviceStatus(node)} /></dd>
      </div>)}</dl>}
  </section>;
}

export function MaintenancePanel({ provider, revision, onFailure, nodes, refresh }: Props) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<Maintenance>();
  const [error, setError] = useState("");
  const [checked, setChecked] = useState("");
  const [loading, setLoading] = useState(false);
  const [sending, setSending] = useState(false);
  const [notice, setNotice] = useState("");
  const pending = useRef(false);
  const read = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!open || sending) return;
    const controller = new AbortController();
    read.current = controller;
    setLoading(true);
    provider.maintenance(controller.signal).then(status => {
      if (controller.signal.aborted) return;
      setData(status);
      setError("");
      if (status.queued) setNotice("");
    }).catch(reason => {
      if (controller.signal.aborted) return;
      setData(undefined);
      setError(failure(reason));
      onFailure(reason);
    }).finally(() => {
      if (controller.signal.aborted) return;
      setChecked(new Date().toISOString());
      setLoading(false);
    });
    return () => controller.abort();
  }, [provider, revision, onFailure, open, sending]);

  async function schedule() {
    if (pending.current || loading || !data?.database_ready || data.queued) return;
    pending.current = true;
    read.current?.abort();
    setSending(true);
    setNotice("");
    try {
      await provider.queueBackup();
      setNotice("Запрос принят. Очередь пока не подтверждена.");
    } catch (reason) {
      onFailure(reason);
      setNotice("Запрос не подтверждён. " + failure(reason));
    } finally {
      // Reconcile only by reading, including after a lost response.
      pending.current = false;
      setLoading(true);
      setSending(false);
      refresh();
    }
  }

  return <details className="maintenance" onToggle={event => {
    if (event.target !== event.currentTarget) return;
    if (event.currentTarget.open) {
      setLoading(true);
      setData(undefined);
    }
    setOpen(event.currentTarget.open);
  }}>
    <summary><Icon name="server" />Состояние центра</summary>
    {open && <div className="maintenance-body">
      <div className="maintenance-tools">
        <span role="status">{sending ? "Отправляем запрос…" : loading ? "Проверяем состояние…" :
          checked && "Проверка · " + formatTime(checked, "medium")}</span>
        <button className="btn" disabled={loading || sending} onClick={refresh}>
          <Icon name="reset" />Проверить снова
        </button>
        {provider.hasLocalSetup() && <a className="text-link" href="/setup/">Перейти в мастер →</a>}
      </div>
      {error && <p role="alert">{error}</p>}
      <div className="maintenance-grid">
        {data && <Services data={data} />}
        <Registry nodes={nodes} />
      </div>
      {notice && !sending && !loading && <p role="status">{notice}</p>}
      {data && <section className="backup">
        <h3>Резервные копии</h3>
        <dl>
          <div><dt>По запросу</dt><dd>{copyTime(data.copies.manual)}</dd></div>
          <div><dt>Перед обновлением</dt><dd>{copyTime(data.copies.update)}</dd></div>
        </dl>
        {data.queued ? <p role="status"><strong>Копия в очереди.</strong> Остановите SCC в мастере и запустите снова.
          Затем проверьте новую дату копии. При смене сборки достаточно копии перед обновлением.</p> :
          data.database_ready && <>
            <p>При следующем запуске SCC сохранит базу и настройки вместе с ключом базы на этом компьютере.
              Папки обмена, профиль Syncthing и журналы в архив не входят. Не передавайте архив другим людям.</p>
            <button className="btn primary" disabled={loading || sending} onClick={schedule}>
              <Icon name="archive" />Запланировать копию
            </button>
          </>}
      </section>}
    </div>}
  </details>;
}
