import { useEffect, useRef, useState } from "react";
import { recommendations, report, type Observation } from "./diagnosis";
import type { ApiProvider } from "../provider";
import type { OnFailure } from "../ui";
import { installation } from "../desktop/distribution/bridge";
import { useDistribution } from "../desktop/distribution/useDistribution";

type Access = { provider: ApiProvider; onFailure: OnFailure };

function Preview({ text, close, provider, onFailure }: Access & { text: string; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const preview = useRef<HTMLPreElement>(null);
  const [url, setUrl] = useState("");
  const { send, pending, saved, problem } = useDistribution(provider, onFailure);
  const desktop = provider.desktop;
  useEffect(() => {
    const element = dialog.current!;
    const file = desktop ? "" : URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
    setUrl(file);
    element.showModal();
    return () => {
      element.close();
      if (file) URL.revokeObjectURL(file);
    };
  }, [text, desktop]);
  return <dialog ref={dialog} className="diagnostic-preview" aria-labelledby="preview-title"
    onCancel={event => pending ? event.preventDefault() : close()}>
    <h2 id="preview-title">Проверьте отчёт</h2>
    <p>В файл попадёт только этот текст. SCC никуда его не отправляет.</p>
    <pre ref={preview}>{text}</pre>
    {desktop && <p role="status">{pending ? "Выберите место сохранения в системном окне." :
      saved ? "Отчёт сохранён." : problem || (!installation() && "Системное сохранение в этой версии SCC недоступно.")}</p>}
    <div className="actions">
      <button className="btn" disabled={pending} onClick={close}>{saved ? "Готово" : "Отмена"}</button>
      {desktop && !saved && installation() && <button className="btn primary" disabled={pending}
        onClick={() => preview.current && void send({ preview: preview.current, text })}>Сохранить TXT</button>}
      {!desktop && url && <a className="btn primary" href={url} download="scc-diagnostics.txt">Сохранить TXT</a>}
    </div>
  </dialog>;
}

export function Diagnostics({ observation, busy, provider, onFailure }:
  Access & { observation: Observation; busy: boolean }) {
  const [preview, setPreview] = useState("");
  const tips = busy ? [] : recommendations(observation);
  return <section className="diagnostics">
    <div>
      <h3>Диагностика</h3>
      {tips.length > 0 && <ul>{tips.map(tip => <li key={tip}>{tip}</li>)}</ul>}
      <p>В отчёте только время проверки, состояние служб, копий и сводка по устройствам.</p>
    </div>
    <button className="btn" disabled={busy || !observation.checked || (provider.desktop && observation.problem === "denied")}
      onClick={() => setPreview(report(observation))}>Посмотреть отчёт</button>
    {preview && <Preview text={preview} close={() => setPreview("")} provider={provider} onFailure={onFailure} />}
  </section>;
}
