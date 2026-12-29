import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "./provider";
import { MockProvider } from "./mock";
import type { ManualPause, Rule, RuleInput } from "./types";
const session = {
  user: { id: "admin-id", login: "admin" },
  csrf_token: "test-csrf",
  expires_at: "2099-01-01T00:00:00Z",
};
const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status });
afterEach(() => vi.unstubAllGlobals());

describe("API boundary", () => {
  it("restores CSRF from the existing HttpOnly session and sends the expected version", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(json(session))
      .mockResolvedValueOnce(json({ version: 4 }));
    vi.stubGlobal("fetch", fetch);
    const provider = new ApiProvider();
    await provider.currentSession();
    await provider.setRuleEnabled({ id: "rule-id", version: 3 } as Rule, false);
    const [url, request] = fetch.mock.calls[1];
    expect(url).toBe("/api/rules/rule-id");
    expect(request.credentials).toBe("same-origin");
    expect(request.headers.get("X-CSRF-Token")).toBe("test-csrf");
    expect(JSON.parse(request.body)).toEqual({
      expected_version: 3,
      enabled: false,
    });
  });
  it("reads every registry page instead of silently dropping items after 100", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(
        json({
          items: Array.from({ length: 100 }, (_, id) => ({ id })),
          total: 101,
        }),
      )
      .mockResolvedValueOnce(json({ items: [{ id: 100 }], total: 101 }));
    vi.stubGlobal("fetch", fetch);
    expect(await new ApiProvider().listNodes()).toHaveLength(101);
    expect(fetch.mock.calls[1][0]).toBe("/api/nodes?limit=100&offset=100");
  });
  it("passes history filters and offsets to the backend, including encoded UTC periods", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValue(json({ items: [], total: 23, limit: 20, offset: 20 }));
    vi.stubGlobal("fetch", fetch);
    await new ApiProvider().listExecutions({
      offset: 20,
      status: "unknown",
      from: "2026-11-01T00:00:00Z",
    });
    const url = new URL(fetch.mock.calls[0][0], "http://localhost");
    expect(url.searchParams.get("offset")).toBe("20");
    expect(url.searchParams.get("status")).toBe("unknown");
    expect(url.searchParams.get("from")).toBe("2026-11-01T00:00:00Z");
  });
  it("retries a lost write with the same key and releases it on acknowledgement", async () => {
    const fetch = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("raw private URL"))
      .mockResolvedValueOnce(
        json({ id: "execution-id", folder_id: "folder-id", status: "applied" }),
      )
      .mockResolvedValueOnce(
        json({ id: "new-id", folder_id: "folder-id", status: "pending" }, 202),
      );
    vi.stubGlobal("fetch", fetch);
    const provider = new ApiProvider();
    await expect(provider.resume("folder-id")).rejects.toMatchObject({
      code: "network_error",
    });
    await provider.resume("folder-id");
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual(
      JSON.parse(fetch.mock.calls[1][1].body),
    );
    await expect(provider.resume("folder-id")).resolves.toMatchObject({
      id: "new-id",
    });
    expect(JSON.parse(fetch.mock.calls[2][1].body).idempotency_key).not.toBe(
      JSON.parse(fetch.mock.calls[1][1].body).idempotency_key,
    );
  });
  it("keeps the original manual command with its key across screens", async () => {
    const command: ManualPause = {
      folder_id: "folder-id",
      desired_paused: true,
      mode: "override",
      rule_id: "rule-id",
      expected_version: 1,
      expires_at: "2027-01-15T12:00:00Z",
    };
    const receipt = {
      id: "original-execution",
      folder_id: command.folder_id,
      desired_paused: command.desired_paused,
      manual_mode: command.mode,
      override_expires_at: command.expires_at,
    };
    const fetch = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("response lost"))
      .mockResolvedValueOnce(json(receipt))
      .mockResolvedValueOnce(json({ ...receipt, id: "next-execution" }, 202));
    vi.stubGlobal("fetch", fetch);
    const provider = new ApiProvider();
    const anotherScreen = provider.forFileFolder("catalog");
    const failed = expect(provider.requestManual(command)).rejects.toMatchObject({
      code: "network_error",
    });
    expect(anotherScreen.manualRequestState(command.folder_id)).toBe("sending");
    expect(anotherScreen.manualRequestState("other-uuid")).toBe("idle");
    await failed;
    expect(anotherScreen.manualRequestState(command.folder_id)).toBe("unconfirmed");
    await expect(
      anotherScreen.requestManual({ ...command, expected_version: 2 }),
    ).rejects.toMatchObject({ code: "manual_retry_required" });
    await expect(anotherScreen.retryManual(command.folder_id)).resolves.toEqual(receipt);

    const originalBody = JSON.parse(fetch.mock.calls[0][1].body);
    expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual(originalBody);
    expect(provider.manualRequestState(command.folder_id)).toBe("idle");
    await provider.requestManual({ ...command, expected_version: 2 });
    const newBody = JSON.parse(fetch.mock.calls[2][1].body);
    expect(newBody.expected_version).toBe(2);
    expect(newBody.idempotency_key).not.toBe(originalBody.idempotency_key);
  });
  it("drops retained manual commands when the session is lost", async () => {
    const fetch = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("response lost"))
      .mockResolvedValueOnce(json({ error: { code: "authentication_required" } }, 401));
    vi.stubGlobal("fetch", fetch);
    const provider = new ApiProvider();
    const folderId = "folder-id";
    await expect(provider.requestManual({ folder_id: folderId, mode: "set", desired_paused: true }))
      .rejects.toMatchObject({ code: "network_error" });
    await expect(provider.listRules()).rejects.toMatchObject({ status: 401 });
    expect(provider.manualRequestState(folderId)).toBe("idle");
    await expect(provider.retryManual(folderId)).rejects.toMatchObject({
      code: "manual_retry_unavailable",
    });
    expect(fetch).toHaveBeenCalledTimes(2);
  });
  it("clears CSRF on auth loss and never shows an upstream error body", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(json(session))
      .mockResolvedValueOnce(
        json(
          { error: { code: "authentication_required", message: "SECRET" } },
          401,
        ),
      )
      .mockResolvedValueOnce(json({ version: 4 }));
    vi.stubGlobal("fetch", fetch);
    const provider = new ApiProvider();
    await provider.currentSession();
    await expect(provider.listRules()).rejects.toMatchObject({
      status: 401,
      message: "Сессия завершена. Войдите снова.",
    });
    await provider.setRuleEnabled({ id: "rule-id", version: 3 } as Rule, false);
    expect(fetch.mock.calls[2][1].headers.has("X-CSRF-Token")).toBe(false);
  });
  it("rejects HTML login/proxy pages returned with HTTP 200", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response("<html>proxy</html>")),
    );
    await expect(new ApiProvider().currentSession()).rejects.toMatchObject({
      code: "invalid_response",
    });
  });
  it("keeps a version conflict distinct from service unavailability", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(json({ error: { code: "version_conflict" } }, 409)),
    );
    await expect(
      new ApiProvider().setRuleEnabled({ id: "r", version: 1 } as Rule, false),
    ).rejects.toMatchObject({ code: "version_conflict", status: 409 });
  });
  it("sends only RulePatch fields when editing a response DTO", async () => {
    const fetch = vi.fn().mockResolvedValue(json({ version: 4 }));
    vi.stubGlobal("fetch", fetch);
    const provider = new ApiProvider();
    const input = {
      folder_id: "folder-id",
      timezone: "Europe/Moscow",
      days_of_week: [1, 2, 3, 4, 5],
      start_time: "10:00",
      end_time: "18:00",
      enabled: true,
      id: "response-only-field",
      version: 3,
      created_at: "response-only-field",
      updated_at: "response-only-field",
    } as unknown as RuleInput;

    await provider.updateRule({ id: "rule-id", version: 3 } as Rule, input);

    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({
      timezone: "Europe/Moscow",
      days_of_week: [1, 2, 3, 4, 5],
      start_time: "10:00",
      end_time: "18:00",
      enabled: true,
      expected_version: 3,
    });
  });
});
describe("isolated demo provider", () => {
  it("keeps fixtures per instance and preserves unknown observations after disabling a rule", async () => {
    const provider = new MockProvider(),
      other = new MockProvider();
    const rule = (await provider.listRules())[0];
    const disabled = await provider.setRuleEnabled(rule, false);
    expect(disabled.version).toBe(3);
    expect((await other.listRules())[0].enabled).toBe(true);
    const folder = (
      await provider.listFolders((await provider.listNodes())[0].id)
    )[0];
    expect(folder.active_rule_id).toBeNull();
    expect(folder.actual_paused).toBeNull();
    expect(folder.is_stale).toBe(true);
    const attempt = await provider.resume(folder.id);
    expect(attempt.status).toBe("pending");
    expect((await provider.listExecutions()).total).toBe(2);
  });
  it("rejects stale versions and duplicate active rules", async () => {
    const provider = new MockProvider(),
      rule = (await provider.listRules())[0];
    await expect(provider.createRule(rule)).rejects.toMatchObject({
      code: "active_rule_conflict",
    });
    await provider.setRuleEnabled(rule, false);
    await expect(provider.setRuleEnabled(rule, false)).rejects.toMatchObject({
      code: "version_conflict",
    });
  });
});

describe("device wizard", () => {
  it("uses the prepared alias, local UUID and session token for writes", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(json(session))
      .mockResolvedValueOnce(json({ id: "n" }, 201))
      .mockResolvedValueOnce(json({ id: "n", enabled: false }));
    vi.stubGlobal("fetch", fetch);
    const provider = new ApiProvider();
    await provider.currentSession();
    await provider.registerNode("office", "Сервер");
    await provider.changeNode("internal/id", { enabled: false });
    expect(
      fetch.mock.calls
        .slice(1)
        .map(([url, r]) => [
          url,
          r.method,
          r.headers.get("X-CSRF-Token"),
          JSON.parse(r.body),
        ]),
    ).toEqual([
      [
        "/api/nodes",
        "POST",
        "test-csrf",
        { connection_ref: "office", display_name: "Сервер" },
      ],
      ["/api/nodes/internal%2Fid", "PATCH", "test-csrf", { enabled: false }],
    ]);
  });
  it("accepts a server without A12 but propagates expired sessions", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce(json({}, 404))
        .mockResolvedValueOnce(json({}, 401)),
    );
    const provider = new ApiProvider();
    const folders = [{ node_id: "n", id: "f" }];
    expect(await provider.listPeerIds(folders)).toEqual([]);
    await expect(provider.listPeerIds(folders)).rejects.toMatchObject({
      status: 401,
    });
  });
  it("uses both local UUIDs and lists unregistered peers once", async () => {
    const anchor = (node_id: string, folder_id: string) => ({
      relationship: "anchor",
      node_id,
      folder_id,
      is_stale: false,
    });
    const peer = { node_id: null, device_id: "PEER", is_stale: true };
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(json({ error: { code: "folder_not_found" } }, 404))
      .mockResolvedValueOnce(
        json({
          participants: [
            anchor("a", "f/1"),
            { node_id: "b", device_id: "MANAGED" },
            peer,
            { node_id: null, device_id: null },
          ],
        }),
      )
      .mockResolvedValueOnce(json({ participants: [anchor("b", "f2"), peer] }));
    vi.stubGlobal("fetch", fetch);
    const ids = await new ApiProvider().listPeerIds([
      { node_id: "n", id: "removed" },
      { node_id: "a", id: "f/1" },
      { node_id: "b", id: "f2" },
    ]);
    expect(ids).toEqual(["PEER"]);
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([
      "/api/topology/nodes/n/folders/removed",
      "/api/topology/nodes/a/folders/f%2F1",
      "/api/topology/nodes/b/folders/f2",
    ]);
  });
  it("ignores neighbours from stale or unrelated topology observations", async () => {
    const anchor = {
      relationship: "anchor",
      node_id: "n",
      folder_id: "f",
      is_stale: false,
    };
    for (const change of [
      { is_stale: true },
      { node_id: "other" },
      { folder_id: "other" },
    ]) {
      const participants = [
        { ...anchor, ...change },
        { node_id: null, device_id: "PEER" },
      ];
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ participants })));
      const ids = await new ApiProvider().listPeerIds([
        { node_id: "n", id: "f" },
      ]);
      expect(ids).toEqual([]);
    }
  });
});

describe("folder topology", () => {
  const folder = { id: "c/1", node_id: "n/1", syncthing_folder_id: "shared" };
  const anchor = { relationship: "anchor", node_id: "n/1", folder_id: "c/1" };
  const data = {
    ...anchor,
    syncthing_folder_id: "shared",
    participants: [anchor],
  };
  it("addresses the pair of internal IDs and accepts a stale anchor", async () => {
    const fetch = vi.fn().mockResolvedValue(
      json({
        ...data,
        participants: [{ ...anchor, is_stale: true, need_bytes: null }],
      }),
    );
    vi.stubGlobal("fetch", fetch);
    const result = await new ApiProvider().getTopology(folder);
    expect(fetch.mock.calls[0][0]).toBe(
      "/api/topology/nodes/n%2F1/folders/c%2F1",
    );
    expect(result.participants[0].need_bytes).toBeNull();
  });
  it("rejects a missing, duplicate or unrelated anchor and wrong envelope", async () => {
    for (const change of [
      { folder_id: "other" },
      { node_id: "other" },
      { syncthing_folder_id: "other" },
      { participants: [{ ...anchor, folder_id: "other" }] },
      { participants: [{ ...anchor, node_id: "other" }] },
      { participants: [] },
      { participants: [anchor, anchor] },
    ]) {
      vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue(json({ ...data, ...change })),
      );
      await expect(new ApiProvider().getTopology(folder)).rejects.toMatchObject(
        {
          code: "invalid_topology",
        },
      );
    }
  });
});

it("rejects a catalog that changed between the target and file reads", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValueOnce(json({ folder_id: "first" }))
      .mockResolvedValueOnce(json({ folder_id: "other", items: [] })),
  );
  const provider = new ApiProvider();
  const target = await provider.fileTarget();
  const files = provider.forFileFolder(target.folder_id);
  await expect(files.listFiles()).rejects.toMatchObject({
    code: "folder_mismatch",
  });
});

it("isolates file targets but shares session expiry across screens", async () => {
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(json(session))
    .mockResolvedValueOnce(json({ folder_id: "second", items: [] }))
    .mockResolvedValueOnce(json({ folder_id: "first", items: [] }))
    .mockResolvedValueOnce(json({ error: { code: "authentication_required" } }, 401))
    .mockResolvedValueOnce(json({ version: 4 }));
  vi.stubGlobal("fetch", fetch);
  const provider = new ApiProvider();
  await provider.currentSession();
  const first = provider.forFileFolder("first");
  const second = provider.forFileFolder("second");
  expect((await second.listFiles()).folder_id).toBe("second");
  expect((await first.listFiles()).folder_id).toBe("first");
  await expect(first.listFiles()).rejects.toMatchObject({ status: 401 });
  await provider.setRuleEnabled({ id: "rule-id", version: 3 } as Rule, false);
  expect(fetch.mock.calls[4][1].headers.has("X-CSRF-Token")).toBe(false);
});

describe("Desktop identity", () => {
  it("does not adopt a different account, session or window during a system request", async () => {
    vi.stubGlobal("location", new URL("http://127.0.0.1:53211/"));
    const headers = { "X-SCC-Local-Center": "1", "X-SCC-Desktop": "1" };
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const provider = new ApiProvider();
    const signal = new AbortController().signal;
    const response = (data: unknown) => new Response(JSON.stringify(data), { headers });
    fetch.mockResolvedValueOnce(response(session));
    const original = (await provider.currentSession()).user;
    for (const reply of [
      response({ ...session, user: { ...session.user, id: "new" } }),
      response({ ...session, user: { ...session.user, role: "operator" } }),
      response({ ...session, csrf_token: "changed" }),
      json(session),
    ]) {
      fetch.mockResolvedValueOnce(reply);
      await expect(provider.verifyDesktopOwner(original, signal)).rejects.toMatchObject({code: "setup_required"});
      expect(provider.currentUser).toBe(original);
      expect(provider.desktop).toBe(true);
    }
    fetch.mockResolvedValueOnce(response(session));
    await provider.verifyDesktopOwner(original, signal);
    fetch.mockResolvedValueOnce(response(session));
    await provider.login("demo", "demo");
    await expect(provider.verifyDesktopOwner(original, signal)).rejects.toMatchObject({code: "setup_required"});
    expect(fetch).toHaveBeenCalledTimes(7);
  });
  for (const [url, local, desktop, expected] of [
    ["http://127.0.0.1:53211/", true, true, true],
    ["http://127.0.0.1:53112/", true, false, false],
    ["http://127.0.0.1:53112/", false, true, false],
    ["https://service.invalid/", true, true, false],
  ] as const) {
    it("requires the local authenticated desktop response at " + url + [local, desktop], async () => {
      vi.stubGlobal("location", new URL(url));
      const fetch = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify(session), {
        headers: { "X-SCC-Local-Center": local ? "1" : "0", "X-SCC-Desktop": desktop ? "1" : "0" },
      })).mockResolvedValueOnce(json({theme: "light"}));
      vi.stubGlobal("fetch", fetch);
      const provider = new ApiProvider();
      await provider.login("demo", "demo");
      expect(provider.desktop).toBe(expected);
      const change = provider.desktopPreferences(new AbortController().signal, { theme: "light" });
      if (!expected) {
        await expect(change).rejects.toMatchObject({code: "setup_required"});
        expect(fetch).toHaveBeenCalledTimes(1);
      } else {
        await change;
        const [path, req] = fetch.mock.calls[1];
        expect(path).toBe("/_desktop/preferences");
        expect(req.method).toBe("PUT");
        expect(req.headers.get("X-CSRF-Token")).toBe(session.csrf_token);
        expect(req.redirect).toBe("error");
        expect(req.body).toBe(JSON.stringify({theme: "light"}));
      }
    });
  }
});

it("binds a desktop start to a single folder picker request", async () => {
  vi.stubGlobal("location", new URL("http://127.0.0.1:53211/"));
  const ticket = { v: 1, id: "a".repeat(32), action: "pick", purpose: "folder" };
  const fetch = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify(session), {
    headers: { "X-SCC-Local-Center": "1", "X-SCC-Desktop": "1" },
  })).mockResolvedValueOnce(json(ticket))
    .mockResolvedValueOnce(json({ phase: "idle", source_node_id: null }))
    .mockResolvedValueOnce(json({ ...ticket, purpose: "move" }));
  vi.stubGlobal("fetch", fetch);
  const api = new ApiProvider();
  await api.login("demo", "demo");
  const change = { action: "start", agent: "11111111-2222-3333-4444-555555555555" } as const;
  await api.changeShare(change);
  expect(fetch.mock.calls[1][0]).toBe("/setup/share/picker");
  expect(fetch.mock.calls[1][1].headers.has("X-SCC-Picker")).toBe(false);
  expect(fetch.mock.calls[2][1].headers.get("X-SCC-Picker")).toBe(ticket.id);
  await expect(api.changeShare(change)).rejects.toMatchObject({ code: "invalid_response" });
  expect(fetch).toHaveBeenCalledTimes(4);
});
