import { useEffect, useRef, useState } from "react";
import { isProviderError, type ApiProvider } from "../../provider";
import type { OnFailure } from "../../ui";
import { distribute, type Outcome } from "./bridge";

const problems = {
  cancelled: "Сохранение отменено.",
  denied: "Сохранение запрещено. Проверьте права владельца и разрешения системы.",
  unsupported_version: "В этой версии приложения системное сохранение недоступно.",
  offline: "Нет связи с источником. Проверьте сеть или используйте уже полученный комплект.",
  invalid_source: "Не удалось подтвердить источник или выпуск. Комплект отклонён.",
  invalid_digest: "Размер или содержимое файла не прошли проверку. Комплект отклонён.",
  invalid_signature: "Не удалось подтвердить подпись издателя. Комплект отклонён.",
  unknown: "Результат не подтверждён. Проверьте файл перед повтором.",
  session: "Сеанс владельца не подтверждён. Войдите заново и проверьте результат перед повтором.",
};

export function useDistribution(provider: ApiProvider, onFailure: OnFailure) {
  const [state, setState] = useState<Outcome | "pending" | "unknown" | "session">();
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), [provider]);

  async function send(target: Parameters<typeof distribute>[2]) {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setState("pending");
    try {
      const outcome = await distribute(provider, controller.signal, target);
      if (!controller.signal.aborted) setState(outcome);
    } catch (error) {
      if (!controller.signal.aborted) {
        setState(isProviderError(error) && error.code === "setup_required" ? "session" : "unknown");
        onFailure(error);
      }
    } finally {
      request.current = null;
    }
  }
  const problem = state && state !== "pending" && state !== "saved" ? problems[state] : "";
  return { send, pending: state === "pending", saved: state === "saved", outcome: state, problem };
}
