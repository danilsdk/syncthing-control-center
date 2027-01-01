import { describe, expect, it } from "vitest";
import type { DeliveryRecipient, DeliveryVersion, DeviceAgent } from "../../types";
import { copyStatus, folderAccess } from "./evidence";
import { available, published, selected } from "./import";
import { offerFor, previewFor, sourceFor } from "./peer";

const now = Date.parse("2026-03-29T04:30:00Z");
const time = new Date(now).toISOString();
const agent: DeviceAgent = {
  agent_id: "agent", device_id: "device", status: "online", display_name: "Демо",
  fingerprint: null, expires_at: time, last_contact_at: time, last_observed_at: time,
  observation_fresh: true, error: null,
  folders: [{folder_id: "shared", allow_files: true, allow_pause: false}],
  observation: { folders: [{folder_id: "shared", can_verify_files: true, can_transfer_files: false}] },
};
describe("Разрешение на одну передачу", () => {
  const group = { copy: "copy", source: agent, peer: { ...agent, device_id: "peer" } };
  const operation = "54081c28-46f8-49ba-9402-74dc40321a53";
  const file = { filename: "Копия.txt", sha256: "a".repeat(64), size: 12 };
  const source = { phase: "available", copy: "copy", operation, directory: "Обмен",
    local_device: "device", peer_device: "peer", files: [file], read: false, write: false,
    verified: false, observed_at: time, scan_at: time } as const;
  const ticket = { phase: "prepared", id: "c".repeat(32), operation, verified: false, ...file,
    copy: "copy", direction: "fetch", device: "peer", directory: "Копии" } as const;

  it("отвергает другую привязку, права без согласия, неверную версию и двусмысленное имя", () => {
    expect(sourceFor(source, group)).toBe(true);
    for (const fields of [{ read: true }, { write: true }, { peer_device: "unknown" }, { copy: "another" },
      { files: [file, file] }, { files: [{ ...file, filename: "a\u202e.txt" }] }, { scan_at: null }])
      expect(sourceFor({ ...source, ...fields }, group)).toBe(false);
  });
  it("связывает просмотр, запрос и квитанцию с одним и тем же файлом", () => {
    const listing = { ...source, files: [file] };
    const command = { action: "fetch", operation, filename: file.filename, sha256: file.sha256 } as const;
    expect(previewFor(ticket, group, listing, command)).toBe(true);
    expect(previewFor({ ...ticket, size: 10 }, group, listing, command)).toBe(false);
    expect(offerFor({ ...ticket, phase: "saved" }, group, ticket)).toBe(true);
    for (const fields of [{ phase: "written" }, { directory: "other" }, { phase: "toString" },
      { device: "alien" }, { id: "1".repeat(32) }, { sha256: "1".repeat(64) }, { verified: true }])
      expect(offerFor({ ...ticket, ...fields }, group, ticket)).toBe(false);
  });
});

const recipient: DeliveryRecipient = {
  device_id: "device", state: "available", required: true, observed_at: time,
  confirmed_at: null, evidence: null,
  content_check: { result: "match", current: true, checked_at: time, verified_at: time },
};

describe("Разрешение на локальную запись", () => {
  const group = { copy: "copy", source: agent, peer: { ...agent, device_id: "peer" } };
  const scope = { copy: "copy", directory: "Демо", local_device: "device", peer_device: "peer", ignore_rules: false };
  const file = { ...scope, id: "1".repeat(32), filename: "demo.txt", size: 6, sha256: "a".repeat(64) };
  const ticket = { ...file, state: "selected" as const, expires_in: 120 };
  const receipt = { ...file, state: "published", verified: false, observation: "pending" };

  it("сверяет группу, каталог, срок и имя", () => {
    expect(selected(ticket, group)).toBe(true);
    for (const change of [{ copy: "other" }, { expires_in: 0 }, { peer_device: "device" },
      { filename: "../demo.txt" }, { directory: "D:\\demo" }, { size: 15 * 1024 * 1024 + 1 }])
      expect(selected({ ...ticket, ...change }, group)).toBe(false);
  });
  it("сверка требует текущего файла и идентификатора наблюдаемой версии", () => {
    const status = { ...scope, state: "available", last: receipt };
    const progress = {local: "current", observation: "observed", independent: true, version: "first"};
    expect(available({...status, progress}, group)).toBe(true);
    for (const change of [{local: "changed"}, {observation: "pending"}, {version: ""},
      {version: undefined}, {independent: 1}, {observation: "unavailable"}])
      expect(available({...status, progress: {...progress, ...change}}, group)).toBe(false);
    expect(available({...status, last: null, progress}, group)).toBe(false);
  });
  it("квитанция относится только к выбранным байтам и не подтверждает доставку", () => {
    expect(published(receipt, group, ticket)).toBe(true);
    for (const change of [{ id: "2".repeat(32) }, { sha256: "b".repeat(64) }, { verified: true }])
      expect(published({ ...receipt, ...change }, group, ticket)).toBe(false);
    expect(available({ ...scope, state: "available", last: receipt }, group)).toBe(true);
    expect(available({ ...scope, state: "available", last: ticket }, group)).toBe(false);
  });
});
const version = { ended_at: null, evidence_supported: true } as DeliveryVersion;
const checked = new Set(["device"]);

describe("Проверка содержимого в окне SCC", () => {
  it("сверка не выдаёт право прямой передачи", () => {
    expect(folderAccess(agent, "shared", now)).toMatchObject({verify: true, transfer: false});
    expect(folderAccess(agent, "other", now)).toMatchObject({verify: false, transfer: false});
    expect(copyStatus(version, recipient, agent, "shared", checked, now)).toBe("Содержимое совпало");
  });
  it("после отзыва, исчезновения разрешения и истечения свежести прежнее совпадение не действует", () => {
    for (const change of [{status: "revoked"}, {folders: []}, {observation_fresh: false},
      {device_id: "other"}, {last_observed_at: "unknown"}, {last_observed_at: new Date(now + 1).toISOString()}] as const) {
      const current = {...agent, ...change} as DeviceAgent;
      expect(copyStatus(version, recipient, current, "shared", checked, now)).toBe("Сверка недоступна");
    }
    expect(copyStatus(version, recipient, agent, "shared", checked, now + 45000)).toBe("Сверка недоступна");
    expect(copyStatus(version, {...recipient, state: "offline"}, agent, "shared", checked, now)).toBe("Ждём устройство");
  });
  it("отсутствие свежей сверки и неподдерживаемая версия не считаются совпадением", () => {
    expect(copyStatus(version, recipient, agent, "shared", new Set(), now)).toBe("Ждём сверку");
    for (const change of [{ended_at: time}, {evidence_supported: false}]) {
      expect(copyStatus({...version, ...change}, recipient, agent, "shared", checked, now)).toBe("Сверка недоступна");
    }
  });
});
