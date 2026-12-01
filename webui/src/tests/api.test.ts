import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  deleteSession,
  disconnectCodex,
  fetchDreamDigest,
  fetchMemoryEntity,
  fetchMemoryEntry,
  fetchMemoryPins,
  fetchMemorySession,
  fetchModelPicker,
  fetchSettings,
  fetchWebuiThread,
  forgetMemoryEntry,
  listSessions,
  listSlashCommands,
  saveSkillFile,
  setApiReauthHandler,
  setMemoryPin,
  startCodexLoopbackAuth,
  updateProviderSettings,
  updateSettings,
  updateWebSearchSettings,
} from "@/lib/api";
import { setCurrentToken } from "@/lib/http";

describe("webui API helpers", () => {
  beforeEach(() => {
    // A successful 401-reauth stores the minted token module-side; reset it so
    // each test's explicit token is the one that reaches the wire.
    setCurrentToken(null);
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        json: async () => ({
          deleted: true,
          key: "websocket:chat-1",
          messages: [],
          title: "",
          authorize_url: "",
          connected: false,
        }),
      }),
    );
  });

  it("percent-encodes websocket keys when fetching webui-thread snapshot", async () => {
    await fetchWebuiThread("tok", "websocket:chat-1");

    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/sessions/websocket%3Achat-1/webui-thread",
      expect.objectContaining({
        headers: { Authorization: "Bearer tok" },
        credentials: "same-origin",
      }),
    );
  });

  it("percent-encodes websocket keys when deleting a session", async () => {
    await deleteSession("tok", "websocket:chat-1");

    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/sessions/websocket%3Achat-1",
      expect.objectContaining({
        method: "DELETE",
        headers: expect.objectContaining({ Authorization: "Bearer tok" }),
      }),
    );
  });

  it("serializes settings updates as a JSON POST body", async () => {
    await updateSettings("tok", {
      model: "openrouter/test",
      provider: "openrouter",
    });

    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/settings",
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({ Authorization: "Bearer tok" }),
        body: JSON.stringify({ model: "openrouter/test", provider: "openrouter" }),
      }),
    );
  });

  it("serializes provider settings updates as a JSON POST body", async () => {
    await updateProviderSettings("tok", {
      provider: "openrouter",
      apiKey: "sk-or-test",
      apiBase: "https://openrouter.ai/api/v1",
    });

    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/settings/provider",
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({ Authorization: "Bearer tok" }),
        body: JSON.stringify({ provider: "openrouter", apiKey: "sk-or-test", apiBase: "https://openrouter.ai/api/v1" }),
      }),
    );
  });

  it("serializes web search settings updates as a JSON POST body", async () => {
    await updateWebSearchSettings("tok", {
      provider: "searxng",
      baseUrl: "https://search.example.com",
    });

    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/settings/web-search",
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({ Authorization: "Bearer tok" }),
        body: JSON.stringify({ provider: "searxng", baseUrl: "https://search.example.com" }),
      }),
    );
  });

  it("maps generated session titles from the sessions list", async () => {
    vi.mocked(fetch).mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        sessions: [
          {
            key: "websocket:chat-1",
            created_at: "2026-05-01T10:00:00",
            updated_at: "2026-05-01T10:01:00",
            title: "优化 WebUI 标题",
          },
        ],
      }),
    } as Response);

    await expect(listSessions("tok")).resolves.toMatchObject([
      {
        key: "websocket:chat-1",
        title: "优化 WebUI 标题",
        preview: "",
      },
    ]);
  });

  it("maps slash command metadata from the commands endpoint", async () => {
    vi.mocked(fetch).mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        commands: [
          {
            command: "/usage",
            title: "Token usage",
            description: "Show cumulative token usage for this session.",
            icon: "bar-chart-3",
          },
          {
            command: "/retry",
            title: "Retry last message",
            description: "Send the previous user message again.",
            icon: "rotate-ccw",
          },
          {
            command: "/history",
            title: "Show conversation history",
            description: "Print the last N messages.",
            icon: "history",
            arg_hint: "[n]",
          },
        ],
      }),
    } as Response);

    await expect(listSlashCommands("tok")).resolves.toEqual([
      {
        command: "/usage",
        title: "Token usage",
        description: "Show cumulative token usage for this session.",
        icon: "bar-chart-3",
        argHint: "",
      },
      {
        command: "/retry",
        title: "Retry last message",
        description: "Send the previous user message again.",
        icon: "rotate-ccw",
        argHint: "",
      },
      {
        command: "/history",
        title: "Show conversation history",
        description: "Print the last N messages.",
        icon: "history",
        argHint: "[n]",
      },
    ]);
    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/commands",
      expect.objectContaining({
        headers: { Authorization: "Bearer tok" },
      }),
    );
  });

  it("uses POST for startCodexLoopbackAuth and DELETE for disconnectCodex (same-origin, not WS-constrained)", async () => {
    await startCodexLoopbackAuth("tok");
    await disconnectCodex("tok");
    const calls = vi.mocked(fetch).mock.calls;
    expect(calls[0][0]).toBe("/api/v1/oauth/codex/start-loopback");
    expect((calls[0][1] as RequestInit).method).toBe("POST");
    expect(calls[1][0]).toBe("/api/v1/oauth/codex");
    expect((calls[1][1] as RequestInit).method).toBe("DELETE");
  });

  it("fetches model picker entries with recents and returns them", async () => {
    vi.mocked(fetch).mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({
        entries: [
          { name: "base-model", provider: "openai_codex", group: "Easy pick", role: "default", ref: "default" },
          { name: "gemini-2.5-pro", provider: "gemini", group: "gemini", role: "catalog", ref: "gemini gemini-2.5-pro" },
        ],
      }),
    } as Response);

    const out = await fetchModelPicker("tok", ["gpt-5"]);

    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/model/picker?recent=gpt-5",
      expect.objectContaining({ headers: { Authorization: "Bearer tok" } }),
    );
    expect(out[0].ref).toBe("default");
    expect(out[1].provider).toBe("gemini");
  });

  it("re-bootstraps and retries once when a request gets 401", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({ ok: false, status: 401 } as Response)
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ agent: { model: "glm-5.1" } }),
      } as Response);
    vi.stubGlobal("fetch", fetchMock);
    setApiReauthHandler(async () => "fresh-token");

    await fetchSettings("stale-token");

    // First call used the stale token, the retry used the fresh one.
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[0][1].headers.Authorization).toBe("Bearer stale-token");
    expect(fetchMock.mock.calls[1][1].headers.Authorization).toBe("Bearer fresh-token");
    setApiReauthHandler(null);
  });

  it("does not loop when the retry also 401s", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue({ ok: false, status: 401 } as Response);
    vi.stubGlobal("fetch", fetchMock);
    setApiReauthHandler(async () => "fresh-token");

    await expect(fetchSettings("stale-token")).rejects.toMatchObject({ status: 401 });
    expect(fetchMock).toHaveBeenCalledTimes(2); // original + one retry, no loop
    setApiReauthHandler(null);
  });

  it("fetchDreamDigest returns the digest from an unwrapped response (no data envelope)", async () => {
    // The endpoint returns the DreamDigest fields directly. Reading res.data
    // here silently yielded undefined and the digest never reached the UI.
    const digest = {
      events: [],
      last_run: { at_ms: 1, sessions: 0, entities: 0, merged: 0, skills: 0 },
      last_run_at_ms: 1,
    };
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        json: async () => digest,
      } as Response),
    );

    const out = await fetchDreamDigest("tok");

    expect(out).toBeDefined();
    expect(out.last_run).toEqual(digest.last_run);
    expect(out.events).toEqual([]);
  });

  it("re-bootstraps and retries once when fetching webui-thread gets 401", async () => {
    // Regression: the bootstrap token expires (~5 min); clicking an old session
    // afterwards must mint a fresh token and retry, not surface an empty thread.
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({ ok: false, status: 401 } as Response)
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ data: { messages: [{ id: "m1" }] } }),
      } as Response);
    vi.stubGlobal("fetch", fetchMock);
    setApiReauthHandler(async () => "fresh-token");

    const out = await fetchWebuiThread("stale-token", "websocket:chat-1");

    // First call used the stale token, the retry used the fresh one.
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[0][1].headers.Authorization).toBe("Bearer stale-token");
    expect(fetchMock.mock.calls[1][1].headers.Authorization).toBe("Bearer fresh-token");
    expect(out?.messages?.[0]?.id).toBe("m1");
    setApiReauthHandler(null);
  });

  it("reads the pinned rules with a GET", async () => {
    const overview = {
      budget: 1500,
      tokens: 93,
      person_tokens: 93,
      over_budget: false,
      pins: [
        { ref: "feedback:reply-language", name: "Reply language", type: "feedback", tokens: 93, owner: "person" },
      ],
    };
    const fetchMock = vi
      .fn()
      .mockResolvedValue({ ok: true, status: 200, json: async () => overview } as Response);
    vi.stubGlobal("fetch", fetchMock);

    const out = await fetchMemoryPins("tok");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/v1/memory/pins");
    expect(init.method).toBeUndefined();
    expect(init.headers.Authorization).toBe("Bearer tok");
    expect(out).toEqual(overview);
  });

  it.each([true, false])("posts a pin change (pinned=%s) and returns the refreshed set", async (pinned) => {
    const overview = { budget: 1500, tokens: 0, person_tokens: 0, over_budget: false, pins: [] };
    const fetchMock = vi
      .fn()
      .mockResolvedValue({ ok: true, status: 200, json: async () => overview } as Response);
    vi.stubGlobal("fetch", fetchMock);

    const out = await setMemoryPin("tok", "feedback:reply-language", pinned);

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/v1/memory/pins");
    expect(init.method).toBe("POST");
    expect(init.headers["Content-Type"]).toBe("application/json");
    expect(JSON.parse(init.body)).toEqual({ ref: "feedback:reply-language", pinned });
    expect(out).toEqual(overview);
  });

  it("surfaces the budget numbers when a pin does not fit (409)", async () => {
    const problem = {
      detail: "the pages you pinned would not fit the always-on budget together",
      details: { tokens: 400, person_tokens: 1200, budget: 1500 },
    };
    const response = { ok: false, status: 409, json: async () => problem };
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({ ...response, clone: () => response } as unknown as Response),
    );

    await expect(setMemoryPin("tok", "practice:long-rule", true)).rejects.toMatchObject({
      name: "ApiError",
      status: 409,
      details: { tokens: 400, person_tokens: 1200, budget: 1500 },
    });
  });

  // Same defect class as webui-thread: these data fetchers used raw fetch() and
  // so bypassed the 401 reauth-retry every request()-based call gets.
  it.each([
    ["fetchMemoryEntity", () => fetchMemoryEntity("stale-token", "ref")],
    ["fetchMemoryEntry", () => fetchMemoryEntry("stale-token", "mem://x")],
    ["fetchMemorySession", () => fetchMemorySession("stale-token", "stem")],
    ["forgetMemoryEntry", () => forgetMemoryEntry("stale-token", "mem://x")],
    ["saveSkillFile", () => saveSkillFile("stale-token", "s", "SKILL.md", "b")],
  ])("re-bootstraps and retries once when %s gets 401", async (_name, call) => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({ ok: false, status: 401, json: async () => ({}) } as Response)
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ data: {}, result: "ok", details: {} }),
      } as Response);
    vi.stubGlobal("fetch", fetchMock);
    setApiReauthHandler(async () => "fresh-token");

    await call();

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[1][1].headers.Authorization).toBe("Bearer fresh-token");
    setApiReauthHandler(null);
  });
});
