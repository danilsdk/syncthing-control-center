import type { StoredFile } from "../provider";
import type { DeliveryVersion } from "../types";

export type CatalogEntry = {
  key: string;
  filename: string;
  name: string;
  size: number;
  sha256: string;
  timestamp: string;
  file?: StoredFile;
  version?: DeliveryVersion;
};

function identity(item: Pick<StoredFile, "filename" | "sha256" | "size">) {
  return JSON.stringify([item.filename, item.sha256, item.size]);
}

export function catalogEntries(files: StoredFile[], versions: DeliveryVersion[]) {
  const filesByVersion = new Map(files.map((file) => [identity(file), file]));
  const tracked = new Set(versions.map(identity));
  const entries: CatalogEntry[] = versions.map((version) => {
    const file = version.ended_at ? undefined : filesByVersion.get(identity(version));
    return {
      key: version.id,
      filename: version.filename,
      name: file?.name ?? version.filename,
      size: version.size,
      sha256: version.sha256,
      timestamp: version.discovered_at,
      file,
      version,
    };
  });
  for (const file of files) {
    if (tracked.has(identity(file))) continue;
    entries.push({
      key: identity(file),
      filename: file.filename,
      name: file.name,
      size: file.size,
      sha256: file.sha256,
      timestamp: file.modified,
      file,
    });
  }
  return entries.sort((a, b) => Date.parse(b.timestamp) - Date.parse(a.timestamp));
}
