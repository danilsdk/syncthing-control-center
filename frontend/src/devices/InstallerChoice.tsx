import { useEffect, useRef, useState } from "react";
import type { ApiProvider } from "../provider";
import type { OnFailure } from "../ui";
import { installation, platforms as targets, type Platform as Target } from "../desktop/distribution/bridge";
import { useDistribution } from "../desktop/distribution/useDistribution";

const repository = "danilsdk/syncthing-control-center";
const releases = {
  latest: "https://api.github.com/repos/" + repository + "/releases/latest",
  downloads: "https://github.com/" + repository + "/releases/download/",
  label: "GitHub Releases · " + repository,
};
const platforms = [
  { title: "Windows x64", names: ["SCC-Windows-x64.exe", "SCC-Windows-x64.msi", "SCC-Windows-x64.zip"] },
  { title: "macOS Apple Silicon", names: ["SCC-macOS-arm64.dmg", "SCC-macOS-arm64.pkg", "SCC-macOS-arm64.tar.gz"] },
];
type Platform = typeof platforms[number];
type Source = typeof releases;
type Package = { tag: string; url: string; name: string };
type Result = { platform: Platform; state: "checking" | "missing" | "failed" } |
  { platform: Platform; state: "available"; file: Package };

async function lookup(source: Source, platform: Platform, signal: AbortSignal): Promise<Package | null> {
  const response = await fetch(source.latest, {
    signal, credentials: "omit", redirect: "error", referrerPolicy: "no-referrer", cache: "no-store",
  });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error();
  const release = await response.json();
  if (release?.draft === true || release?.prerelease === true) return null;
  const tag = release?.tag_name;
  if (release?.draft !== false || release.prerelease !== false ||
      typeof tag !== "string" || !/^v?\d{1,5}\.\d{1,5}\.\d{1,5}(?:\.dev\d{1,5})?$/.test(tag) ||
      !Array.isArray(release.assets)) throw new Error();

  // Construct the only accepted path from the trusted source and fixed filenames.
  // Never follow an arbitrary URL supplied in release metadata.
  for (const name of platform.names) {
    const asset = release.assets.find((item: { name?: unknown }) => item?.name === name);
    if (!asset || asset.state !== "uploaded" || !Number.isSafeInteger(asset.size) || asset.size <= 0) continue;
    const url = source.downloads + tag + "/" + name;
    if (asset.browser_download_url !== url) throw new Error();
    return { tag, url, name };
  }
  return null;
}

type Props = { provider: ApiProvider; onFailure: OnFailure; invite: () => void };

function DesktopInstaller({ provider, onFailure }: Props) {
  const [target, setTarget] = useState<Target>();
  const { send, pending, saved, problem, outcome } = useDistribution(provider, onFailure);
  const info = installation();
  const systems = Object.keys(targets) as Target[];
  const missing = systems.filter(os => info?.packages?.[os] === "missing");
  return <section className="desktop-installer" aria-label="Установщик SCC">
    <div>
      <h2>Комплект для второго компьютера</h2>
      {info && (missing.length === systems.length ?
        <p className="installer-result">В этом приложении пока нет доступных установщиков. Если SCC уже есть на втором компьютере, можно сразу создать приглашение.</p> :
        <p>Выберите систему второго компьютера. SCC сначала проверит сохранённую копию.
          Для загрузки нового установщика нужен интернет.</p>)}
    </div>
    {info ? <div className="installer-platforms">
      {systems.map(os => {
        const availability = info.packages?.[os];
        const label = availability === "missing" ? "Недоступен" : availability === "cached" ? "На диске" : "Проверить";
        return <button key={os} type="button" className="btn" aria-pressed={target === os}
          disabled={pending || availability === "missing"} onClick={() => { setTarget(os); void send(os); }}>
          {targets[os]}<span>{label}</span>
        </button>;
      })}
    </div> : <p>В этой версии SCC получение установщика недоступно. Можно использовать готовый комплект.</p>}
    {!target && missing.length === 1 && <p className="installer-result" role="status">
      Установщик для {targets[missing[0]]} пока недоступен. Если у вас уже есть комплект, установите его на втором компьютере.
    </p>}
    {target && <div role="status" className="installer-result">
      <strong>{targets[target]}</strong>
      {pending ? <p>Проверяем выпуск, файл и подпись издателя. Подтвердите сохранение в системном окне.</p> :
        saved ? <p>Проверенный комплект сохранён. Передайте его на второй компьютер и откройте там SCC.</p> :
        info?.packages?.[target] === "missing" && outcome === "denied" ?
          <p>Установщик для этой системы пока недоступен в SCC.</p> :
        outcome === "unsupported_version" ?
          <p>Эта версия SCC не может проверить установщик для выбранной системы. Используйте готовый комплект.</p> :
          <p>{problem}</p>}
    </div>}
  </section>;
}

export function InstallerChoice(props: Props & { source?: Source }) {
  return <>
    {props.provider.desktop ? <DesktopInstaller {...props} /> : <BrowserInstaller source={props.source} />}
    <div className="device-toolbar">
      <div>
        <h3>Комплект уже есть?</h3>
        <p>Откройте SCC на втором компьютере. Интернет не нужен. Срок приглашения начнётся после нажатия кнопки.</p>
      </div>
      <button type="button" className="btn primary" onClick={props.invite}>Добавить компьютер</button>
    </div>
  </>;
}

function BrowserInstaller({ source = releases }: { source?: Source }) {
  const [result, setResult] = useState<Result>();
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function select(platform: Platform) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setResult({ platform, state: "checking" });
    const timer = setTimeout(() => {
      if (controller.signal.aborted) return;
      controller.abort();
      setResult({ platform, state: "failed" });
    }, 12000);
    try {
      const file = await lookup(source, platform, controller.signal);
      if (!controller.signal.aborted)
        setResult(file ? { platform, state: "available", file } : { platform, state: "missing" });
    } catch {
      if (!controller.signal.aborted) setResult({ platform, state: "failed" });
    } finally {
      clearTimeout(timer);
    }
  }

  return <>
    <div>
      <h2>Комплект для второго компьютера</h2>
      <p>Выберите систему второго компьютера, чтобы проверить выпуск. Для проверки нужен интернет.</p>
    </div>
    <div className="installer-platforms">
      {platforms.map(platform => <button key={platform.title} type="button" className="btn"
        aria-pressed={result?.platform === platform} onClick={() => select(platform)}>
        {platform.title}<span aria-hidden="true">→</span>
      </button>)}
    </div>
    {result && <div role="status" className="installer-result">
      {result.state === "checking" && <p>Проверяем выпуск для {result.platform.title}…</p>}
      {result.state === "missing" && <p>Для {result.platform.title} комплект пока не опубликован.</p>}
      {result.state === "failed" && <p>Не удалось проверить источник. Проверьте подключение и выберите систему ещё раз.</p>}
      {result.state === "available" && <>
        <strong>SCC {result.file.tag} · {result.platform.title}</strong>
        <p>Источник · {source.label}</p>
        <a className="text-link" href={result.file.url}
          rel="noopener noreferrer" referrerPolicy="no-referrer" target="_blank">
          Скачать {result.file.name} ↗
        </a>
        <p>Передайте файл на второй компьютер и откройте там SCC до создания приглашения.</p>
      </>}
    </div>}
  </>;
}
