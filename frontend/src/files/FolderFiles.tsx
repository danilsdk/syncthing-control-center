import { useCallback } from "react";
import type { WorkspaceData } from "../folders";
import { isProviderError, type ApiProvider } from "../provider";
import { ResourceNotice, useResource } from "../ui";
import { DirectFiles } from "./direct";
import { GatewayFiles } from "./gateway";

export function FolderFiles(props: WorkspaceData & { folderId: string; provider: ApiProvider }) {
  const { folderId, provider, revision, onFailure, onRefresh } = props;
  const load = useCallback(async (signal: AbortSignal) => {
    try {
      return await provider.storageMode(folderId, signal);
    } catch (reason) {
      // The A15 gateway also runs on installations predating the A19 mode endpoint.
      if (isProviderError(reason) && (reason.code === "invalid_response" ||
          (reason.status === 404 && reason.code === "request_failed"))) return null;
      throw reason;
    }
  }, [folderId, provider]);
  const mode = useResource(load, revision, onFailure, true);
  if (mode.data === undefined) return <ResourceNotice resource={mode} onRetry={onRefresh} />;
  if (mode.data?.mode === "device_only")
    return <DirectFiles key={mode.data.revision} {...props} storage={mode.data} />;
  return <GatewayFiles key={mode.data?.revision ?? 0} {...props} showDirectArchive={!!mode.data?.revision} />;
}
