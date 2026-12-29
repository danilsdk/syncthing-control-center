import { useState } from "react";
import "./next-step.css";

// The local wizard keeps its own key. Do not copy it into application state,
// links or API requests. The wizard independently authorizes access on return.
export function hasLocalSetup(): boolean {
  if (location.hostname !== "127.0.0.1" || location.protocol !== "http:") return false;
  try {
    return Object.hasOwn(sessionStorage, "scc-setup");
  } catch {
    return false;
  }
}

export function SetupNextStep() {
  const [hidden, setHidden] = useState(() => sessionStorage.getItem("scc-setup-hint") === "hidden");
  if (hidden) return null;
  return (
    <section className="setup-next" aria-labelledby="setup-title">
      <div>
        <h2 id="setup-title">Подключите ещё один компьютер</h2>
        <p>В мастере полной сборки выберите «Пригласить компьютер». На втором устройстве откройте SCC в той же сети и сверьте коды.</p>
      </div>
      <div className="setup-actions">
        <a className="btn primary" href="/setup/">Открыть мастер</a>
        <button type="button" className="quiet" onClick={() => {
          setHidden(true);
          sessionStorage.setItem("scc-setup-hint", "hidden");
        }}>Позже</button>
      </div>
    </section>
  );
}
