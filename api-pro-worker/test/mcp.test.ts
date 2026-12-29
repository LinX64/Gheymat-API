import { afterEach, describe, expect, it, vi } from "vitest";
import { handle } from "../src/index";
import { FORECAST, HISTORY, LATEST, api, feedFetch, makeDeps, makeEnv, provision, stubFetch } from "./helpers";

afterEach(() => vi.unstubAllGlobals());

type Rpc = { id?: number; result?: Record<string, unknown>; error?: { code: number; message: string } };
type Called = { content: { type: string; text: string }[]; isError?: boolean };

async function setup(overrides = {}) {
  const env = makeEnv({ MCP: "on", ...overrides });
  const deps = makeDeps();
  stubFetch([feedFetch({ "v1/latest": { doc: LATEST }, "v1/history/usd": { doc: HISTORY }, "v1/ai/forecast/usd": { doc: FORECAST } })]);
  const { key } = await provision(env, "pro");
  const send = (message: unknown, withKey: string | undefined = key) =>
    handle(api("/v1/mcp", withKey, { method: "POST", body: typeof message === "string" ? message : JSON.stringify(message) }), env, deps);
  const rpc = async (method: string, params?: unknown, withKey: string | undefined = key) =>
    (await (await send({ jsonrpc: "2.0", id: 1, method, params }, withKey)).json()) as Rpc;
  const tool = async (name: string, args?: unknown, withKey: string | undefined = key) =>
    (await rpc("tools/call", { name, arguments: args }, withKey)).result as unknown as Called;
  return { env, deps, key, send, rpc, tool };
}

describe("mcp handshake", () => {
  it("answers initialize, ping and the tool list without a key", async () => {
    const { rpc } = await setup();
    const hello = await rpc("initialize", { protocolVersion: "2025-06-18", capabilities: {} }, undefined);
    expect(hello.result).toMatchObject({ protocolVersion: "2025-06-18", capabilities: { tools: {} }, serverInfo: { name: "gheymat" } });
    expect(((await rpc("initialize", { protocolVersion: "1999-01-01" }, undefined)).result as { protocolVersion: string }).protocolVersion).toBe("2025-11-25");
    expect((await rpc("ping", undefined, undefined)).result).toEqual({});
    const tools = ((await rpc("tools/list", undefined, undefined)).result as { tools: { name: string; description: string; annotations: unknown }[] }).tools;
    expect(tools.map((t) => t.name)).toEqual(["get_prices", "get_price_history", "get_forecast"]);
    expect(tools.every((t) => t.description.includes("stale") && JSON.stringify(t.annotations).includes("readOnlyHint"))).toBe(true);
    expect(tools[2].description).toContain("not financial advice");
  });
  it("accepts notifications with 202 and refuses other shapes", async () => {
    const { send, rpc, env, deps } = await setup();
    const note = await send({ jsonrpc: "2.0", method: "notifications/initialized" });
    expect([note.status, await note.text()]).toEqual([202, ""]);
    expect((await send("{")).status).toBe(400);
    expect((await send([{ jsonrpc: "2.0", id: 1, method: "ping" }])).status).toBe(400);
    expect((await send({ id: 1, method: "ping" })).status).toBe(400);
    expect((await send(JSON.stringify({ jsonrpc: "2.0", id: 1, method: "ping", pad: "x".repeat(17000) }))).status).toBe(413);
    expect((await rpc("resources/list")).error?.code).toBe(-32601);
    const get = await handle(api("/v1/mcp"), env, deps);
    expect([get.status, get.headers.get("allow"), await get.json()]).toEqual([405, "POST", { error: "method_not_allowed" }]);
  });
  it("is absent while the switch is off", async () => {
    const { send } = await setup({ MCP: "off" });
    expect((await send({ jsonrpc: "2.0", id: 1, method: "ping" })).status).toBe(404);
  });
});

describe("mcp tools", () => {
  it("serve the same bodies as the REST endpoints and cost one request each", async () => {
    const { env, deps, key, tool } = await setup();
    for (const [name, args, path] of [
      ["get_prices", undefined, "/v1/rates"],
      ["get_prices", { code: "btc" }, "/v1/rates/btc"],
      ["get_price_history", { code: "usd", days: 2 }, "/v1/history/usd?days=2"],
      ["get_forecast", { code: "usd" }, "/v1/forecast/usd"],
    ] as const) {
      const called = await tool(name, args);
      expect(called.isError).toBeUndefined();
      expect(JSON.parse(called.content[0].text)).toEqual(await (await handle(api(path, key), env, deps)).json());
    }
    expect((await handle(api("/v1/rates", key), env, deps)).headers.get("x-ratelimit-remaining")).toBe("9991");
  });
  it("never serve without a valid key", async () => {
    const { tool, env } = await setup();
    for (const withKey of [undefined, "gdk_nope", `gdk_${"a".repeat(43)}`]) {
      const called = await tool("get_prices", undefined, withKey as string | undefined);
      expect(called.isError).toBe(true);
      expect(called.content[0].text).toMatch(/missing_key|invalid_key/);
      expect(called.content[0].text).toContain(`${env.SITE_URL}/api`);
      expect(called.content[0].text).not.toContain("rates");
    }
  });
  it("report unknown codes as tool errors and bad calls as invalid params", async () => {
    const { tool, rpc } = await setup();
    for (const code of ["zzz", "../rates", "usd/x", "usd?days=1"]) {
      const called = await tool("get_prices", { code });
      expect([called.isError, called.content[0].text.includes("unknown_code")]).toEqual([true, true]);
    }
    for (const params of [
      { name: "delete_everything" },
      { name: "get_forecast" },
      { name: "get_prices", arguments: { code: 5 } },
      { name: "get_prices", arguments: [] },
      { name: "get_price_history", arguments: { code: "usd", days: "2&x=1" } },
    ]) {
      expect((await rpc("tools/call", params)).error?.code).toBe(-32602);
    }
  });
});
