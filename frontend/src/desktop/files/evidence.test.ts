import { describe, expect, it } from "vitest";
import type { DeliveryRecipient, DeliveryVersion, DeviceAgent } from "../../types";
import { copyStatus, folderAccess } from "./evidence";

const now = Date.parse("2026-03-29T04:30:00Z");
const time = new Date(now).toISOString();
const agent: DeviceAgent = {
  agent_id: "agent", device_id: "device", status: "online", display_name: "Демо",
  fingerprint: null, expires_at: time, last_contact_at: time, last_observed_at: time,
  observation_fresh: true, error: null,
  folders: [{folder_id: "shared", allow_files: true, allow_pause: false}],
  observation: { folders: [{folder_id: "shared", can_verify_files: true, can_transfer_files: false}] },
};
const recipient: DeliveryRecipient = {
  device_id: "device", state: "available", required: true, observed_at: time,
  confirmed_at: null, evidence: null,
  content_check: { result: "match", current: true, checked_at: time, verified_at: time },
};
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
