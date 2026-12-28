import { useEffect, useRef, useState } from "react";
import { recommendations, report, type Observation } from "./diagnosis";

function Preview({ text, close }: { text: string; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [url, setUrl] = useState("");
  useEffect(() => {
    const element = dialog.current!;
    const file = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
    setUrl(file);
    element.showModal();
    return () => {
      element.close();
      URL.revokeObjectURL(file);
    };
  }, [text]);
  return <dialog ref={dialog} className="diagnostic-preview" aria-labelledby="preview-title" onCancel={close}>
    <h2 id="preview-title">Проверьте отчёт</h2>
    <p>В файл попадёт только этот текст. SCC никуда его не отправляет.</p>
    <pre>{text}</pre>
    <div className="actions">
      <button className="btn" onClick={close}>Отмена</button>
      {url && <a className="btn primary" href={url} download="scc-diagnostics.txt">Сохранить TXT</a>}
    </div>
  </dialog>;
}

export function Diagnostics({ observation, busy }: { observation: Observation; busy: boolean }) {
  const [preview, setPreview] = useState("");
  const tips = busy ? [] : recommendations(observation);
  return <section className="diagnostics">
    <div>
      <h3>Диагностика</h3>
      {tips.length > 0 && <ul>{tips.map(tip => <li key={tip}>{tip}</li>)}</ul>}
      <p>В отчёте только время проверки, состояние служб, копий и сводка по устройствам.</p>
    </div>
    <button className="btn" disabled={busy || !observation.checked}
      onClick={() => setPreview(report(observation))}>Посмотреть отчёт</button>
    {preview && <Preview text={preview} close={() => setPreview("")} />}
  </section>;
}
