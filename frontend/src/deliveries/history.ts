import { useCallback, useEffect, useState } from "react";
import { isProviderError, type ApiProvider } from "../provider";
import type { DeliverySummary, DeliveryVersion } from "../types";
import { useResource, type OnFailure } from "../ui";

export function useDeliveryHistory(
  provider: ApiProvider,
  folderId: string,
  revision: number,
  onFailure: OnFailure,
  mode: "server" | "direct" | "server-with-archive",
) {
  const [updates, setUpdates] = useState(0);
  const [pages, setPages] = useState(1);
  const refresh = useCallback(() => setUpdates((count) => count + 1), []);
  const load = useCallback(async (signal: AbortSignal): Promise<{
    items: DeliveryVersion[];
    more: boolean;
    warning?: string;
    summary?: DeliverySummary;
  }> => {
    async function read(direct: boolean) {
      const items = new Map<string, DeliveryVersion>();
      let summary: DeliverySummary | undefined;
      let total = 0;
      let offset = 0;
      for (let page = 0; page < pages; page++) {
        const result = await provider.deliveryHistory(folderId, offset, signal, direct);
        if (!page) {
          total = result.total;
          summary = result.summary;
        }
        for (const item of result.items) items.set(item.id, item);
        offset += result.items.length;
        if (!result.items.length || offset >= total || offset > 100_000) break;
      }
      return { summary, items: [...items.values()], more: offset < total && offset <= 100_000 };
    }
    if (mode !== "server-with-archive") return read(mode === "direct");
    const [primary, archive] = await Promise.allSettled([read(false), read(true)]);
    for (const result of [primary, archive])
      if (result.status === "rejected" && isProviderError(result.reason) && result.reason.status === 401)
        throw result.reason;
    if (primary.status === "rejected" && archive.status === "rejected") throw primary.reason;
    const items = new Map<string, DeliveryVersion>();
    if (primary.status === "fulfilled")
      for (const item of primary.value.items) items.set(item.id, item);
    if (archive.status === "fulfilled")
      for (const item of archive.value.items)
        if (item.ended_at && !items.has(item.id)) items.set(item.id, item);
    return {
      items: [...items.values()],
      // The direct archive can also include closed server versions.
      summary: primary.status === "fulfilled" ? primary.value.summary : undefined,
      more: (primary.status === "fulfilled" && primary.value.more) ||
        (archive.status === "fulfilled" && archive.value.more),
      warning: primary.status === "rejected" ? "История VPS сейчас недоступна." :
        archive.status === "rejected" ? "Архив прямой передачи сейчас недоступен." : undefined,
    };
  }, [provider, folderId, pages, mode]);
  const history = useResource(load, revision + updates, onFailure, true);
  useEffect(() => {
    if (history.loading) return;
    const timer = setTimeout(refresh, 8000);
    return () => clearTimeout(timer);
  }, [history.loading, refresh]);
  return { history, refreshHistory: refresh, moreHistory: () => setPages((count) => count + 1) };
}
