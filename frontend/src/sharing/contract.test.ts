import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../provider";
import { eligible, cancelledAccess, confirmedCopy, shareResponse, type Plan } from "./contract";

const id = (n: number) =>
  "ba230000-0000-4000-8000-" + n.toString().padStart(12, "0");
const result: Plan = {
  source_node_id: id(1),
  target_node_id: id(2),
  agent_id: id(3),
  operation: id(4),
  syncthing_folder_id: "group",
  mode: "sendreceive",
  phase: "verified",
  label: "Demo",
  peer: "Test",
  peer_id: "TEST123",
  path: "/demo",
  source: "configured",
  target: "empty",
  confirmation: null,
  others: [],
  steps: ["add_member"],
  peer_steps: ["create_folder"],
  expires: 130,
  outcomes: [
    { node_id: id(1), action: "add_member", status: "verified" },
    { node_id: id(2), action: "create_folder", status: "verified" },
  ],
};
const now = new Date().toISOString();
const json = (value: unknown) => new Response(JSON.stringify(value));
const list = (item: unknown) => json({ items: [item], total: 1 });
afterEach(() => vi.unstubAllGlobals());

describe("Local sharing API", () => {
  it("only offers another share to the known LAN registration with pause access", () => {
    const peer = {
      display_name: "Device", device_id: "peer", agent_id: id(2), node_id: id(3),
      status: "online" as const, observation_fresh: true, fingerprint: null,
      expires_at: "", last_contact_at: null, last_observed_at: null, error: null,
      observation: null, folders: [{folder_id: "one", allow_pause: true, allow_files: false}],
    };
    expect(eligible(peer, [id(1)])).toBeFalsy();
    expect(eligible(peer, [id(2)])).toBe(true);
    expect(eligible({...peer, observation_fresh: false}, [id(2)])).toBeFalsy();
  });
  it("keeps local control explicit and bound to known registrations", () => {
    expect(shareResponse({ ...result, control_requested: true, control_agreed: false })).toBeTruthy();
    expect(() => shareResponse({ ...result, control_agreed: true })).toThrow();
    expect(() => shareResponse({ ...result, control_requested: "yes" })).toThrow();
    expect(() => shareResponse({ ...result, control_agents: ["any"] })).toThrow();
  });
  it("accepts a complete reviewed result and a center without a source", () => {
    expect(shareResponse(result)).toEqual(result);
    expect(shareResponse({ phase: "idle", source_node_id: null }).phase).toBe(
      "idle",
    );
    expect(
      shareResponse({ ...result, phase: "pending", confirmation: id(11) })
        .phase,
    ).toBe("pending");
  });
  it.each([
    { phase: "review", confirmation: null },
    { phase: "unknown" },
    { target_node_id: id(1) },
    { operation: "stale" },
    { peer_steps: ["add_path"] },
    { target: null },
    { outcomes: [] },
    { outcomes: [result.outcomes[0], result.outcomes[0]] },
    {
      outcomes: [
        result.outcomes[0],
        { ...result.outcomes[1], status: "unknown" },
      ],
    },
    {
      outcomes: [result.outcomes[0], { ...result.outcomes[1], node_id: id(1) }],
    },
  ])("rejects incomplete or contradictory results %#", (change) => {
    expect(() => shareResponse({ ...result, ...change })).toThrow();
  });
  it("does not accept an unrelated copy, missing freshness or a changed registration", async () => {
    for (const variant of [
      "wrong-agent",
      "wrong-node",
      "stale",
      "missing",
      "different-copy",
      "incomplete",
      "valid",
    ]) {
      const fetch = vi.fn().mockResolvedValueOnce(
        list({
          agent_id: variant === "wrong-agent" ? id(88) : id(3),
          node_id: id(2),
          device_id: "peer",
          status: "online",
          observation_fresh: true,
          folders: [],
          observation: { folders: [{ folder_id: "group" }] },
        }),
      );
      for (const index of [1, 2])
        fetch.mockResolvedValueOnce(
          list({
            id: id(10 + index),
            node_id: id(index),
            label: "Demo",
            present: true,
            config_observed_at: now,
            is_stale: false,
            syncthing_folder_id:
              variant === "different-copy" && index === 2
                ? "unrelated"
                : "group",
          }),
        );
      const fresh = {
        present: true,
        api_status: "ok",
        topology_observed_at: now,
        is_stale: false,
      };
      fetch.mockResolvedValueOnce(
        json({
          node_id: id(1),
          folder_id: id(11),
          syncthing_folder_id: "group",
          participants: [
            {
              ...fresh,
              node_id: id(1),
              folder_id: id(11),
              relationship: "anchor",
            },
            {
              ...fresh,
              node_id: variant === "wrong-node" ? id(9) : id(2),
              folder_id: id(12),
              relationship:
                variant === "incomplete" ? "incomplete" : "confirmed",
              device_id: "peer",
              is_stale: variant === "missing" ? undefined : variant === "stale",
            },
          ],
        }),
      );
      vi.stubGlobal("fetch", fetch);
      const copy = await confirmedCopy(
        new ApiProvider(),
        result,
        new AbortController().signal,
      );
      expect(copy?.id, variant).toBe(variant === "valid" ? id(11) : undefined);
    }
  });
  it("binds a revocation to the registration and target in the cancelled plan", () => {
    const row = {
      display_name: "Device", device_id: "peer", agent_id: id(3), node_id: id(2),
      status: "revoked" as const, observation_fresh: false, fingerprint: null,
      expires_at: "", last_contact_at: null, last_observed_at: null, error: null,
      observation: null, folders: [],
    };
    expect(cancelledAccess(row, id(3), id(2))).toBe("revoked");
    expect(cancelledAccess(row, id(1), id(2))).toBe("unknown");
    expect(cancelledAccess(row, id(3), id(1))).toBe("unknown");
    expect(cancelledAccess({ ...row, node_id: null }, id(3), id(2))).toBe("unknown");
    expect(cancelledAccess({ ...row, status: "offline" }, id(3), id(2))).toBe("other");
  });

  it("reads just the current registration without caching or following redirects", async () => {
    const fetch = vi.fn().mockResolvedValue(json({ agent_id: id(3), status: "revoked" }));
    vi.stubGlobal("fetch", fetch);
    await new ApiProvider().agentStatus(id(3), new AbortController().signal);
    expect(fetch).toHaveBeenCalledOnce();
    expect(fetch).toHaveBeenCalledWith(
      "/api/agents/" + id(3),
      expect.objectContaining({ mode: "same-origin", cache: "no-store", redirect: "error" }),
    );
  });

  it("does not contact the registry before verification", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    await confirmedCopy(
      new ApiProvider(),
      { ...result, phase: "pending" },
      new AbortController().signal,
    );
    expect(fetch).not.toHaveBeenCalled();
  });
});
