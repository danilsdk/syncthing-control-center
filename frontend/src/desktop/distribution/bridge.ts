import type { ApiProvider } from "../../provider";

export const platforms = { "windows-x64": "Windows x64", "macos-arm64": "macOS Apple Silicon" };
export type Platform = keyof typeof platforms;
type Action = { action: "package"; release: "stable"; platform: Platform } |
  { action: "save"; purpose: "diagnostics" };
type Message = Action & { v: 1; id: string };
type Listen = (event: { data: unknown }) => void;
type WebView = {
  postMessage(message: Message): void;
  addEventListener(name: "message", listener: Listen): void;
  removeEventListener(name: "message", listener: Listen): void;
};
type HostWindow = Window & {
  // Read-only facts supplied by the shell for this document. Never infer
  // architecture, signature or release availability from the user agent.
  sccDistribution?: {
    v: number;
    platform: Platform;
    signature: "verified" | "failed" | "unknown";
    packages?: Partial<Record<Platform, "missing" | "cached">>;
  };
  chrome?: { webview?: WebView };
  webkit?: { messageHandlers?: { scc?: { postMessage(message: Message): Promise<unknown> } } };
};

export function installation() {
  const info = (window as HostWindow).sccDistribution;
  if (info?.v === 1 && (info.platform === "windows-x64" || info.platform === "macos-arm64")) return info;
}

const outcomes = [
  "cancelled", "denied", "unsupported_version", "offline", "invalid_source",
  "invalid_digest", "invalid_signature", "saved",
] as const;
export type Outcome = typeof outcomes[number];

export function result(value: unknown, id: string): Outcome {
  const reply = value as { id: string; v: number; action: string; status: Outcome };
  if (reply?.v !== 1 || reply.id !== id || reply.action !== "result" ||
      Object.keys(reply).length !== 4 || !outcomes.includes(reply.status)) throw new Error();
  return reply.status;
}

// A41 v1. The native side owns the picker, signature checks and file write.
// No URLs, paths, report bytes, credentials or session identifiers cross this channel.
function invoke(message: Message, signal: AbortSignal) {
  const host = window as HostWindow;
  const info = installation();
  const view = info?.platform === "windows-x64" ? host.chrome?.webview : undefined;
  const mac = info?.platform === "macos-arm64" ? host.webkit?.messageHandlers?.scc : undefined;
  if (!view && !mac) return Promise.resolve<Outcome>("unsupported_version");
  return new Promise<Outcome>((resolve, reject) => {
    const timer = setTimeout(fail, 180_000);
    function cleanup() {
      clearTimeout(timer);
      signal.removeEventListener("abort", fail);
      view?.removeEventListener("message", receive);
    }
    function fail() {
      cleanup();
      reject(new Error());
    }
    function complete(data: unknown) {
      cleanup();
      try { resolve(result(data, message.id)); }
      catch { reject(new Error()); }
    }
    function receive({ data }: { data: unknown }) {
      if ((data as { id?: string })?.id === message.id) complete(data);
    }
    if (signal.aborted) return fail();
    signal.addEventListener("abort", fail, { once: true });
    try {
      if (view) {
        view.addEventListener("message", receive);
        view.postMessage(message);
      } else {
        mac!.postMessage(message).then(complete, fail);
      }
    } catch { fail(); }
  });
}

export async function distribute(
  provider: ApiProvider, signal: AbortSignal,
  target: Platform | { preview: HTMLPreElement; text: string },
) {
  const account = provider.currentUser;
  await provider.verifyDesktopOwner(account, signal);
  const id = crypto.randomUUID().replaceAll("-", "");
  const file = typeof target !== "string";
  if (file) {
    if (!target.preview.isConnected || target.preview.textContent !== target.text) throw new Error();
    target.preview.dataset.sccReport = id;
  }
  try {
    const outcome = await invoke(file
      ? { v: 1, id, action: "save", purpose: "diagnostics" }
      : { v: 1, id, action: "package", release: "stable", platform: target }, signal);
    await provider.verifyDesktopOwner(account, signal);
    if (file) {
      if (!target.preview.isConnected || target.preview.dataset.sccReport !== id ||
          target.preview.textContent !== target.text ||
          !["saved", "denied", "cancelled", "unsupported_version"].includes(outcome)) throw new Error();
    }
    return outcome;
  } finally {
    if (file && target.preview.dataset.sccReport === id) delete target.preview.dataset.sccReport;
  }
}
