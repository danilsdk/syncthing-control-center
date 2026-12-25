import { useEffect, useRef, useState } from "react";
import type { ApiProvider } from "../provider";
import type { LocalInvitation } from "../types";
import type { OnFailure } from "../ui";

type Props = { provider: ApiProvider; onFailure: OnFailure; refresh: () => void };
type Action = "invite" | "approve" | "cancel";

export function Invitation({ provider, onFailure, refresh }: Props) {
  const [info, setInfo] = useState<LocalInvitation>();
  const [version, setVersion] = useState(0);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const active = useRef(false);
  const pending = useRef(false);
  const cancelling = useRef(false);
  const read = useRef<AbortController | null>(null);
  const reload = () => setVersion(v => v + 1);

  useEffect(() => {
    const controller = new AbortController();
    read.current = controller;
    let timer: ReturnType<typeof setTimeout>;
    let expiry: ReturnType<typeof setTimeout>;
    async function check() {
      try {
        const status = await provider.localInvitation(controller.signal);
        if (controller.signal.aborted) return;
        clearTimeout(expiry);
        setFailed(false);
        setInfo(status);
        if (status.expires > 0) {
          active.current = true;
          if (cancelling.current) setNotice("Приглашение ещё активно. Проверьте код перед повтором.");
          cancelling.current = false;
          // Never leave an old code actionable while waiting for a slow response.
          expiry = setTimeout(() => setInfo(undefined), status.expires * 1000);
          timer = setTimeout(check, 1500);
        } else if (active.current) {
          active.current = false;
          setNotice(cancelling.current ? "Приглашение больше не действует." :
            "Приглашение завершено или срок истёк. Проверьте список компьютеров.");
          cancelling.current = false;
          refresh();
        }
      } catch (error) {
        if (controller.signal.aborted) return;
        setFailed(true);
        setInfo(undefined);
        onFailure(error);
      }
    }
    void check();
    return () => {
      controller.abort();
      clearTimeout(timer);
      clearTimeout(expiry);
    };
  }, [provider, version, onFailure, refresh]);

  async function act(action: Action) {
    if (pending.current || !info) return;
    if (action === "approve" && (!info.proof || info.approved)) return;
    pending.current = true;
    setBusy(true);
    read.current?.abort();
    setNotice("");
    setInfo(undefined);
    try {
      await provider.changeLocalInvitation(action, info.proof ?? undefined);
      cancelling.current = action === "cancel";
    } catch (error) {
      setNotice("Не удалось подтвердить действие. Проверьте текущее приглашение.");
      onFailure(error);
    } finally {
      pending.current = false;
      setBusy(false);
      reload();
    }
  }

  return (
    <section className="device-wizard local-invite" aria-label="Подключение компьютера">
      {notice && <p role="status">{notice}</p>}
      {failed ? (
        <>
          <p role="alert">Приглашения недоступны. Откройте полный комплект SCC на компьютере с центром.</p>
          <button type="button" className="btn" onClick={reload}>Проверить ещё раз</button>
        </>
      ) : !info ? (
        <p role="status">{busy ? "Обновляем приглашение…" : "Проверяем приглашение…"}</p>
      ) : !info.expires ? (
        <div className="device-toolbar">
          <h2>Компьютеры в локальной сети</h2>
          <button type="button" className="btn primary" onClick={() => act("invite")}>Добавить компьютер</button>
        </div>
      ) : (
        <>
          <h2>{!info.proof ? "Ожидаем второй компьютер" : info.approved
            ? "Ожидаем подтверждения на втором компьютере" : "Сверьте код на обоих экранах"}</h2>
          {info.proof ? (
            <>
              <output className="local-code">{info.proof}</output>
              <p>Если коды отличаются или запрос вам незнаком, отзовите приглашение.</p>
            </>
          ) : (
            <>
              <p>На втором компьютере откройте SCC и выберите «Подключиться к центру». Выберите найденный код или введите его вручную.</p>
              {info.codes.map(code => <output className="local-code" key={code}>{code}</output>)}
              {info.codes.length === 0 && <p>Проверьте подключение к локальной сети. Код пока недоступен.</p>}
            </>
          )}
          <p>Осталось {Math.floor(info.expires / 60)} мин {info.expires % 60} с</p>
          <div className="device-actions">
            {info.proof && !info.approved && (
              <button type="button" className="btn primary" onClick={() => act("approve")}>Код совпадает, разрешить</button>
            )}
            <button type="button" className="btn" onClick={() => act("cancel")}>Отозвать приглашение</button>
          </div>
        </>
      )}
      {info?.unavailable && <p role="alert">Проверьте подключение к сети и повторите приглашение.</p>}
    </section>
  );
}
