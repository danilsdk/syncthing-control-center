import { useCallback, useEffect, useRef, useState } from "react";
import { Icon } from "../icons";
import { ApiProvider, isProviderError } from "../provider";
import type { DeviceAgent, Folder, Node } from "../types";
import { attempts, cancelledAccess, confirmedCopy, eligible, steps, terminal } from "./contract";
import type { Plan, ShareAction, ShareState } from "./contract";
import "./share.css";

type Props = {
  provider: ApiProvider;
  nodes: Node[];
  folders: Folder[];
  current?: string;
  onFailure: (error: unknown) => void;
  refresh: () => void;
  close: () => void;
  completed: (copy: Folder, peer: string) => void;
};

function Start({
  source,
  controlled,
  tracked,
  current,
  nodes,
  folders,
  provider,
  onFailure,
  choose,
  busy,
  close,
}: Props & {
  source: string | null;
  controlled?: string[];
  tracked?: string[];
  busy: boolean;
  choose: (change: ShareAction) => void;
}) {
  const [agents, setAgents] = useState<DeviceAgent[]>();
  const [error, setError] = useState(false);
  const [revision, retry] = useState(0);
  const [selected, select] = useState("");
  const [control, setControl] = useState(false);
  const autoChoice = useRef(true);
  const local = folders.filter((f) => f.node_id === source && f.present);
  const [folder, setFolder] = useState(
    local.find((f) => f.id === current)?.id ?? "",
  );
  useEffect(() => {
    if (!source) return;
    const controller = new AbortController();
    async function read() {
      try {
        const list = await provider.listAgents(controller.signal);
        if (!controller.signal.aborted) {
          if (autoChoice.current) {
            const ready = list.filter((a) => eligible(a, controlled));
            if (ready.length === 1) select(ready[0].agent_id);
            autoChoice.current = false;
          }
          setAgents(list);
          setError(false);
        }
      } catch (reason) {
        if (controller.signal.aborted) return;
        onFailure(reason);
        setError(true);
      }
    }
    void read();
    const timer = setInterval(read, 10000);
    return () => {
      controller.abort();
      clearInterval(timer);
    };
  }, [source, revision, onFailure, provider, controlled]);

  if (!source)
    return (
      <>
        <p>Подключите Syncthing на этом компьютере, чтобы выбрать папку.</p>
        <a className="btn primary" href="/setup/">
          Настройка центра
        </a>
      </>
    );
  if (error)
    return (
      <>
        <p role="alert">Не удалось проверить подключённые компьютеры.</p>
        <button className="btn" onClick={() => retry((n) => n + 1)}>
          Проверить ещё раз
        </button>
      </>
    );
  if (!agents) return <p role="status">Ищем подключённые компьютеры…</p>;
  const connected = agents.filter(
    (a) =>
      eligible(a, controlled) &&
      nodes.some(
        (n) =>
          n.id === a.node_id &&
          n.enabled &&
          n.via_agent &&
          n.syncthing_device_id === a.device_id,
      ),
  );
  if (!connected.length)
    return (
      <>
        <p>
          Нет доступного второго компьютера. Подключите его к центру или
          откройте на нём SCC и дождитесь обновления статуса.
        </p>
        <a className="btn primary" href="#/devices" onClick={close}>
          Перейти к устройствам
        </a>
      </>
    );
  const peer = connected.find((a) => a.agent_id === selected);
  const configured = tracked?.includes(folder);
  const existing = local.find((f) => f.id === folder);
  const unavailable =
    !!folder &&
    (!existing ||
      existing.actual_paused !== false ||
      existing.is_stale !== false);
  return (
    <>
      <p>
        Укажите папку на этом компьютере. Место для второй копии выберут на
        другом устройстве.
      </p>
      <label>
        Папка в центре
        <select
          value={folder}
          disabled={busy}
          onChange={(event) => { setFolder(event.target.value); setControl(false); }}
        >
          <option value="">Выбрать новую папку на компьютере…</option>
          {local.map((f) => (
            <option key={f.id} value={f.id}>
              {f.label}
              {local.some((other) => other !== f && other.label === f.label)
                ? " · " + f.syncthing_folder_id
                : ""}
            </option>
          ))}
        </select>
        <Icon name="down" />
      </label>
      {unavailable && (
        <p className="share-warning">
          Для этой папки нужна свежая конфигурация без паузы. Выберите другую
          папку или проверьте состояние Syncthing.
        </p>
      )}
      <label>
        Второй компьютер
        <select
          disabled={busy}
          value={peer?.agent_id ?? ""}
          onChange={(event) => select(event.target.value)}
        >
          {!peer && <option value="">Выберите компьютер</option>}
          {connected.map((a) => (
            <option value={a.agent_id} key={a.agent_id}>
              {a.display_name} · {a.device_id.slice(0, 7)}
            </option>
          ))}
        </select>
        <Icon name="down" />
      </label>
      {configured && <p className="share-help">Контроль версий этой папки уже настроен. Управлять разрешением можно в настройках центра.</p>}
      {controlled && !configured && (
        <label className="share-control">
          <input type="checkbox" checked={control} disabled={busy}
            onChange={(event) => setControl(event.target.checked)} />
          <span>
            <strong>Проверять версии файлов на обоих компьютерах</strong>
            <span className="share-help">С согласия второго участника SCC будет читать поддерживаемые файлы в корне папки и сохранять имена и контрольные суммы в центре. Загрузка через браузер останется выключенной.</span>
          </span>
        </label>
      )}
      <p className="share-help">
        Обмен начнётся только после разрешения на втором компьютере и вашего
        подтверждения плана.
      </p>
      <div className="share-footer">
        <button
          className="btn primary"
          disabled={!peer || busy || !!unavailable}
          onClick={() =>
            peer &&
            choose({
              action: "start",
              agent: peer.agent_id,
              ...(folder ? { folder } : {}),
              ...(controlled && !configured && control ? { control: true as const } : {}),
            })
          }
        >
          {busy
            ? "Ожидаем выбор папки…"
            : folder
              ? "Запросить разрешение"
              : "Выбрать папку"}
          <Icon name="arrow" />
        </button>
      </div>
    </>
  );
}

function Computer({ plan, remote = false }: { plan: Plan; remote?: boolean }) {
  const id = remote ? plan.target_node_id : plan.source_node_id;
  const items = remote ? plan.peer_steps : plan.steps;
  const contents = remote ? plan.target : plan.source;
  return (
    <section className="share-computer">
      <strong>
        {remote ? plan.peer + " · " + plan.peer_id : "Этот компьютер"}
      </strong>
      <span>
        {!remote
          ? plan.path
          : contents === null
            ? "Ожидаем выбор папки"
            : contents === "configured"
              ? "Уже подключённая папка"
              : contents === "empty"
                ? "Выбрана пустая папка"
                : "Выбрана непустая папка"}
      </span>
      {contents && !items.length && <span>Изменения не нужны</span>}
      {items.map((action) => {
        const row = plan.outcomes.find(
          (item) => item.node_id === id && item.action === action,
        );
        return (
          <div className="share-step" key={action}>
            <span>{steps[action]}</span>
            <span data-state={row?.status}>
              {row ? attempts[row.status] : "В плане"}
            </span>
          </div>
        );
      })}
    </section>
  );
}

function Review({ plan, nodes }: { plan: Plan; nodes: Node[] }) {
  const ended = Object.hasOwn(terminal, plan.phase);
  return (
    <>
      <section className="share-pair">
        <Computer plan={plan} />
        <Computer plan={plan} remote />
      </section>
      {!ended && plan.phase !== "verified" && (
        <>
          <p>
            {plan.mode === "sendonly"
              ? "Центр только отправляет изменения."
              : "Изменения и удаления передаются в обе стороны."}
          </p>
          {plan.target === "nonempty" && (
            <p className="share-warning">
              На втором компьютере уже есть файлы. Содержимое папок объединится.
              Возможны конфликты версий.
            </p>
          )}
          {plan.others.length > 0 && (
            <p className="share-warning">
              Другие участники этой папки тоже получат доступ к файлам.{" "}
              {plan.others
                .map((id) => {
                  const known = nodes.find((n) => n.syncthing_device_id === id);
                  return known
                    ? known.display_name + " · " + id.slice(0, 7)
                    : id;
                })
                .join(", ")}
            </p>
          )}
          {plan.control_requested && <p className="share-help">
            {plan.control_agreed
              ? "Обе стороны разрешили контроль. После подтверждения SCC начнёт сверять версии файлов в этой папке."
              : plan.phase === "waiting"
                ? "Ожидаем согласие на проверку версий файлов."
                : "Второй компьютер разрешил только обмен. Новая проверка версий не включится."}
          </p>}
          <p className="share-help">
            Файлы хранятся на устройствах. Участники обмена не становятся
            обязательными получателями для проверки доставки. Веб-доступ не
            меняется.
          </p>
        </>
      )}
      {ended && (
        <p>
          Уже применённые изменения и файлы сохраняются. Для нового запроса
          потребуется повторный выбор.
        </p>
      )}
    </>
  );
}

function CancelledAccess({
  plan,
  provider,
  onFailure,
}: Pick<Props, "provider" | "onFailure"> & { plan: Plan }) {
  const [access, setAccess] = useState<"reading" | "revoked" | "other" | "unknown">("reading");
  const [revision, retry] = useState(0);
  const { agent_id, target_node_id } = plan;

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    async function read() {
      try {
        const agent = await provider.agentStatus(agent_id, signal);
        if (!signal.aborted) setAccess(cancelledAccess(agent, agent_id, target_node_id));
      } catch (error) {
        if (signal.aborted) return;
        onFailure(error);
        setAccess("unknown");
      }
    }
    void read();
    return () => controller.abort();
  }, [provider, agent_id, target_node_id, onFailure, revision]);

  if (access === "other") return null;
  if (access === "reading") return <p role="status">Проверяем доступ второго компьютера…</p>;
  return access === "revoked" ? (
    <p className="share-warning" role="status">
      Доступ второго компьютера отозван. Для нового обмена подключите его
      заново в разделе «Устройства».
    </p>
  ) : (
    <div className="share-warning">
      <p role="status">Не удалось проверить доступ второго компьютера.</p>
      <button className="btn" onClick={() => {
        setAccess("reading");
        retry((value) => value + 1);
      }}>
        Проверить доступ
      </button>
    </div>
  );
}

function Verify({
  plan,
  provider,
  folders,
  onFailure,
  refresh,
  completed,
  close,
}: Props & { plan: Plan }) {
  const [copy, setCopy] = useState<Folder>();
  const [slow, setSlow] = useState(false);
  const [dismissing, setDismissing] = useState(false);
  const [revision, retry] = useState(0);
  const finished = useRef(false);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    const controller = new AbortController();
    const deadline = Date.now() + 45000;
    async function check() {
      try {
        const result = await confirmedCopy(provider, plan, controller.signal);
        if (controller.signal.aborted) return;
        if (result) {
          setCopy(result);
          refresh();
          timer = setTimeout(() => setSlow(true), 15000);
          return;
        }
      } catch (error) {
        if (controller.signal.aborted) return;
        onFailure(error);
      }
      if (Date.now() > deadline) setSlow(true);
      else timer = setTimeout(check, 2200);
    }
    void check();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [provider, plan, refresh, onFailure, revision]);

  useEffect(() => {
    if (
      !copy ||
      finished.current ||
      !folders.some(
        (f) =>
          f.id === copy.id &&
          f.node_id === copy.node_id &&
          f.syncthing_folder_id === copy.syncthing_folder_id &&
          f.present &&
          f.is_stale === false,
      )
    )
      return;
    finished.current = true;
    // Dismiss only this terminal operation. A lost dismissal cannot trigger another write.
    void provider
      .changeShare({ action: "cancel", operation: plan.operation })
      .catch(onFailure);
    completed(copy, plan.peer);
  }, [copy, folders, provider, plan, onFailure, completed]);

  async function dismiss() {
    setDismissing(true);
    try {
      await provider.changeShare({
        action: "cancel",
        operation: plan.operation,
      });
      close();
    } catch (error) {
      onFailure(error);
      setDismissing(false);
    }
  }
  return (
    <>
      <p role="status">
        {slow
          ? "Настройки сохранены. Свежих данных о связи двух копий пока нет. Проверьте, что оба компьютера в сети."
          : "Настройки подтверждены. Проверяем связь двух копий в реестре…"}
      </p>
      <p className="share-help">
        {plan.control_agreed
          ? "Сверка начнётся после обновления обеих копий. Результаты появятся в разделе «Копии файлов»."
          : "Доставку конкретных файлов нужно проверить отдельно."}
      </p>
      <div className="share-footer">
        {slow ? (
          <button className="quiet" disabled={dismissing} onClick={dismiss}>
            Закрыть без проверки связи
          </button>
        ) : (
          <button className="quiet" onClick={close}>
            Свернуть
          </button>
        )}
        {slow && (
          <button
            className="btn"
            disabled={dismissing}
            onClick={() => {
              setCopy(undefined);
              setSlow(false);
              retry((n) => n + 1);
            }}
          >
            Проверить связь
          </button>
        )}
      </div>
    </>
  );
}

const phaseTitle = {
  idle: "Поделиться папкой",
  waiting: "Запрос отправлен",
  review: "Проверьте план обмена",
  applying: "Настраиваем обмен",
  pending: "Настройка приостановлена",
  verified: "Проверяем связь",
  ...terminal,
};

export function ShareDialog(props: Props) {
  const { close, provider, onFailure } = props;
  const dialog = useRef<HTMLDialogElement>(null);
  const [data, setData] = useState<ShareState>();
  const [failure, setFailure] = useState("");
  const [notice, setNotice] = useState("");
  const [sending, setSending] = useState<ShareAction["action"]>();
  const lastChange = useRef(0);
  const [revision, reload] = useState(0);
  const generation = useRef(0);
  const plan = data?.phase !== "idle" ? data : undefined;
  const ended = plan && Object.hasOwn(terminal, plan.phase);

  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => {
      generation.current++;
      lastChange.current++;
      element.close();
    };
  }, []);

  useEffect(() => {
    if (sending && sending !== "apply") return;
    const id = ++generation.current;
    let timer: ReturnType<typeof setTimeout>;
    const controller = new AbortController();
    async function read() {
      try {
        const value = await provider.shareStatus(controller.signal);
        if (id !== generation.current || controller.signal.aborted) return;
        setData(value);
        setFailure("");
        if (
          value.phase === "idle" ||
          value.phase === "verified" ||
          Object.hasOwn(terminal, value.phase)
        )
          return;
        timer = setTimeout(read, value.phase === "applying" ? 600 : 1500);
      } catch (error) {
        if (id !== generation.current || controller.signal.aborted) return;
        onFailure(error);
        setFailure(
          "Нет актуального плана. Восстановите связь с центром и проверьте статус.",
        );
      }
    }
    void read();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [sending, provider, onFailure, revision]);

  useEffect(() => {
    if (data?.phase === "verified") setNotice("");
  }, [data?.phase]);

  async function send(change: ShareAction) {
    if (sending && !(change.action === "cancel" && sending === "apply")) return;
    const current = ++lastChange.current;
    generation.current++;
    setSending(change.action);
    setFailure("");
    setNotice("");
    try {
      const next = await provider.changeShare(change);
      if (current === lastChange.current) setData(next);
    } catch (error) {
      if (current !== lastChange.current) return;
      onFailure(error);
      setNotice(
        isProviderError(error) && error.status === 409
          ? "Запрос отклонён. Проверьте доступность компьютера и папки. Вложенные папки Syncthing и каталоги с ограниченным доступом нельзя подключить."
          : "Ответ не получен. Проверяем состояние без повтора команды.",
      );
    } finally {
      if (current === lastChange.current) {
        setSending(undefined);
        reload((value) => value + 1);
      }
    }
  }

  return (
    <dialog
      className="share-dialog"
      ref={dialog}
      aria-labelledby="share-title"
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
    >
      <div className="share-top">
        <div>
          <div className="share-caption">
            {plan ? plan.label : "Обмен между компьютерами"}
          </div>
          <h2 id="share-title" aria-live="polite">
            {data ? phaseTitle[data.phase] : "Получаем настройки…"}
          </h2>
        </div>
        <button
          className="iconbtn"
          aria-label="Закрыть окно обмена"
          onClick={close}
        >
          <Icon name="close" />
        </button>
      </div>
      {notice && data?.phase !== "cancelled" && (
        <p className="share-warning" role="status">
          {notice}
        </p>
      )}
      {failure ? (
        <>
          <p role="alert">{failure}</p>
          <button className="btn" onClick={() => reload((value) => value + 1)}>
            Проверить статус
          </button>
        </>
      ) : data?.phase === "idle" ? (
        <Start
          {...props}
          source={data.source_node_id}
          controlled={data.control_agents}
          tracked={data.control_folders}
          busy={!!sending}
          choose={send}
        />
      ) : (
        plan && (
          <>
            {plan.phase === "waiting" && (
              <p role="status">
                Откройте SCC на втором компьютере. Выберите там папку и нажмите
                «Разрешить обмен».
              </p>
            )}
            {plan.phase === "pending" && (
              <p className="share-warning">
                Часть изменений могла примениться. Восстановите связь. Перед
                продолжением SCC проверит выполненные шаги.
              </p>
            )}
            {plan.phase === "cancelled" && (
              <CancelledAccess
                key={`${plan.operation}:${plan.agent_id}:${plan.target_node_id}`}
                plan={plan}
                provider={provider}
                onFailure={onFailure}
              />
            )}
            <Review plan={plan} nodes={props.nodes} />
            {plan.phase === "verified" ? (
              <Verify {...props} plan={plan} />
            ) : (
              <div className="share-footer">
                {!ended && (
                  <small>
                    Осталось {Math.floor(plan.expires / 60)} мин{" "}
                    {plan.expires % 60} с
                  </small>
                )}
                <button
                  className="quiet"
                  disabled={sending === "cancel"}
                  onClick={() =>
                    send({ action: "cancel", operation: plan.operation })
                  }
                >
                  {ended ? "Готово" : "Отменить запрос"}
                </button>
                {plan.confirmation && (
                  <button
                    className="btn primary"
                    disabled={!!sending || plan.expires === 0}
                    onClick={() =>
                      plan.confirmation &&
                      send({
                        action: "apply",
                        operation: plan.operation,
                        confirmation: plan.confirmation,
                      })
                    }
                  >
                    {plan.phase === "pending"
                      ? "Проверить и продолжить"
                      : "Подтвердить обмен"}
                  </button>
                )}
              </div>
            )}
          </>
        )
      )}
    </dialog>
  );
}
