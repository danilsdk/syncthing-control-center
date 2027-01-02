import { useEffect, useRef, useState } from "react";
import { Icon } from "../icons";
import { ApiProvider, isProviderError } from "../provider";
import type { Node } from "../types";
import { Badge, formatTime, type OnFailure, type Resource } from "../ui";
import { deviceStatus, type Maintenance } from "./contract";
import { problems, summarize, type Problem } from "./diagnosis";
import { Diagnostics } from "./Diagnostics";
import { installation, platforms } from "../desktop/distribution/bridge";
import "./maintenance.css";

type Props = {
  provider: ApiProvider;
  revision: number;
  onFailure: OnFailure;
  nodes: Resource<Node[]>;
  refresh: () => void;
};

const returnFlag = "scc-return-maintenance";

function returning() {
  try { return sessionStorage.getItem(returnFlag) === "1"; }
  catch { return false; }
}

function failure(error: unknown): Problem {
  if (isProviderError(error)) {
    if (error.code === "setup_required") return "session";
    if (error.status === 403) return "denied";
    if (error.status === 409) return "starting";
    if (error.status === 503) return "unavailable";
    if (error.code === "network_error") return "offline";
  }
  return "invalid";
}

function copyTime(date: string | null | undefined) {
  return date === undefined ? "Ещё не создавалась" : date === null ? "Архив недоступен" : formatTime(date, "medium");
}

function Services({ data, desktop }: { data: Maintenance; desktop: boolean }) {
  const info = desktop && installation();
  return <>
    <section>
      <h3>{desktop ? "О программе" : "Состав комплекта"}</h3>
      <dl>
        <div><dt>SCC</dt><dd>{data.version}</dd></div>
        {desktop && <>
          <div><dt>Платформа</dt><dd>{info ? platforms[info.platform] : "Не подтверждена"}</dd></div>
          <div><dt>Подпись издателя</dt><dd>{info && info.signature === "verified" ? "Проверена" :
            info && info.signature === "failed" ? "Проверка не пройдена" : "Нет результата проверки"}</dd></div>
        </>}
        <div><dt>PostgreSQL</dt><dd>{data.postgres}</dd></div>
        <div><dt>Syncthing</dt><dd>{data.bundled_syncthing ?? "Не входит в комплект"}</dd></div>
      </dl>
      <details className="build-id">
        <summary>Сборка · {data.build.slice(0, 12)}</summary>
        <code>{data.build}</code>
      </details>
      {desktop && <a className="text-link" href="#/devices">Комплект для второго компьютера →</a>}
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
  const [open, setOpen] = useState(returning);
  const [data, setData] = useState<Maintenance>();
  const [problem, setProblem] = useState<Problem>();
  const [checked, setChecked] = useState("");
  const [loading, setLoading] = useState(false);
  const [sending, setSending] = useState(false);
  const [notice, setNotice] = useState("");
  const pending = useRef(false);
  const read = useRef<AbortController | null>(null);

  useEffect(() => {
    if (returning()) {
      sessionStorage.removeItem(returnFlag);
      requestAnimationFrame(() => document.querySelector<HTMLElement>("details.maintenance summary")?.focus());
    }
    function restored(event: PageTransitionEvent) {
      if (!event.persisted) return;
      if (returning()) sessionStorage.removeItem(returnFlag);
      refresh();
    }
    window.addEventListener("pageshow", restored);
    return () => window.removeEventListener("pageshow", restored);
  }, [refresh]);

  useEffect(() => {
    if (!open || sending) return;
    if (!provider.hasLocalSetup()) {
      setProblem("session");
      setData(undefined);
      setChecked(new Date().toISOString());
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    read.current = controller;
    setLoading(true);
    provider.maintenance(controller.signal).then(status => {
      if (controller.signal.aborted) return;
      setData(status);
      setProblem(undefined);
      if (status.queued) setNotice("");
    }).catch(reason => {
      if (controller.signal.aborted) return;
      setData(undefined);
      setProblem(failure(reason));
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
      setNotice("Запрос не подтверждён. " + problems[failure(reason)]);
    } finally {
      // Reconcile only by reading, including after a lost response.
      pending.current = false;
      setLoading(true);
      setSending(false);
      refresh();
    }
  }

  return <details className="maintenance" open={open} onToggle={event => {
    if (event.target !== event.currentTarget || open === event.currentTarget.open) return;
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
        {provider.hasLocalSetup() && problem !== "denied" && problem !== "offline" &&
          <a className="text-link" href="/setup/" onClick={() => {
            try { sessionStorage.setItem(returnFlag, "1"); } catch { /* Navigation still works. */ }
          }}>Перейти в мастер →</a>}
      </div>
      {problem && <p role="alert">{problems[problem]}</p>}
      <div className="maintenance-grid">
        {data && <Services data={data} desktop={provider.desktop} />}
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
      <Diagnostics provider={provider} onFailure={onFailure} busy={loading || sending || nodes.loading}
        observation={{ checked, problem, data, devices: summarize(nodes.error ? undefined : nodes.data) }} />
    </div>}
  </details>;
}
