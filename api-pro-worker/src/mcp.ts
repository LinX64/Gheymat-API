import type { Deps, Env } from "./env";
import { fail, json, readCapped } from "./http";

type Serve = (request: Request, env: Env, deps: Deps, segments: string[]) => Promise<Response>;
type Args = Record<string, unknown>;

const MAX_BODY = 16 * 1024;
const VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26"];
const HEADERS = { allow: "POST" };
const CODE = { type: "string", description: "A price code from get_prices, for example usd." };
const COMMON =
  "Each rate names its own quote currency in `quote` (toman or usd) and the amount it prices in `unit`. `stale: true` means the data is older than usual; say so. Needs an API key and costs one request of its daily limit.";
const READ_ONLY = { readOnlyHint: true, openWorldHint: false };

const TOOLS = [
  {
    name: "get_prices",
    title: "Current prices",
    description: `Current Iranian market prices: currencies, gold, coins and crypto. Without \`code\` it returns every rate. ${COMMON}`,
    inputSchema: { type: "object", properties: { code: CODE }, additionalProperties: false },
    annotations: READ_ONLY,
  },
  {
    name: "get_price_history",
    title: "Price history",
    description: `Daily prices of one code for the last 1 to 365 days (30 when \`days\` is left out), in the quote currency that get_prices shows for it. ${COMMON}`,
    inputSchema: {
      type: "object",
      properties: { code: CODE, days: { type: "integer", minimum: 1, maximum: 365 } },
      required: ["code"],
      additionalProperties: false,
    },
    annotations: READ_ONLY,
  },
  {
    name: "get_forecast",
    title: "Price forecast",
    description: `A statistical estimate for one code: a likely price with a low and a high bound for \`horizonDays\` ahead. It is an estimate that is often wrong, not financial advice; say so. Not every code has one. ${COMMON}`,
    inputSchema: { type: "object", properties: { code: CODE }, required: ["code"], additionalProperties: false },
    annotations: READ_ONLY,
  },
];

const RESOURCES: Record<string, string> = { get_prices: "rates", get_price_history: "history", get_forecast: "forecast" };

const reply = (id: unknown, result: unknown) => json(200, { jsonrpc: "2.0", id, result }, HEADERS);
const refuse = (id: unknown, code: number, message: string, status = 200) =>
  json(status, { jsonrpc: "2.0", id: id ?? null, error: { code, message } }, HEADERS);

function targetOf(name: unknown, args: Args): { segments: string[]; query: string } | null {
  const resource = typeof name === "string" && Object.hasOwn(RESOURCES, name) ? RESOURCES[name] : undefined;
  const { code, days } = args;
  if (!resource || (code !== undefined && typeof code !== "string")) return null;
  if (resource === "rates") return { segments: code === undefined ? [resource] : [resource, code], query: "" };
  if (code === undefined || (days !== undefined && !(Number.isInteger(days) && (days as number) >= 1 && (days as number) <= 365))) return null;
  return { segments: [resource, code], query: resource === "history" && days !== undefined ? `?days=${days}` : "" };
}

async function call(request: Request, env: Env, deps: Deps, serve: Serve, params: Args): Promise<unknown | null> {
  const args = params.arguments ?? {};
  if (typeof args !== "object" || args === null || Array.isArray(args)) return null;
  const target = targetOf(params.name, args as Args);
  if (target === null) return null;
  const inner = new Request(new URL(`/v1/${target.segments[0]}${target.query}`, request.url), { headers: request.headers });
  const res = await serve(inner, env, deps, target.segments);
  const text = await res.text();
  if (res.ok) return { content: [{ type: "text", text }] };
  const plans = [401, 402, 403].includes(res.status) ? ` Keys and plans: ${env.SITE_URL}/api` : "";
  return { content: [{ type: "text", text: `${text}${plans}` }], isError: true };
}

export async function handleMcp(request: Request, env: Env, deps: Deps, serve: Serve): Promise<Response> {
  if (env.MCP !== "on") return fail(404, "not_found");
  if (request.method !== "POST") return fail(405, "method_not_allowed", HEADERS);
  const version = request.headers.get("mcp-protocol-version");
  if (version !== null && !VERSIONS.includes(version)) return refuse(null, -32600, "Unsupported protocol version", 400);
  const body = await readCapped(request, MAX_BODY);
  if (body === null) return refuse(null, -32600, "Request too large", 413);
  let message: Args;
  try {
    message = JSON.parse(body);
  } catch {
    return refuse(null, -32700, "Parse error", 400);
  }
  if (typeof message !== "object" || message === null || Array.isArray(message) || message.jsonrpc !== "2.0" || typeof message.method !== "string") {
    return refuse(null, -32600, "Invalid request", 400);
  }
  const { id, method } = message;
  if (id === undefined || id === null) return new Response(null, { status: 202 });
  const params = typeof message.params === "object" && message.params !== null ? (message.params as Args) : {};
  if (method === "initialize") {
    const asked = params.protocolVersion;
    return reply(id, {
      protocolVersion: typeof asked === "string" && VERSIONS.includes(asked) ? asked : VERSIONS[0],
      capabilities: { tools: {} },
      serverInfo: { name: "gheymat", title: "Gheymat prices", version: "1.0.0" },
      instructions: `Iranian market prices, history and forecasts from Gheymat. Every tool call needs an API key as a Bearer token: ${env.SITE_URL}/api`,
    });
  }
  if (method === "ping") return reply(id, {});
  if (method === "tools/list") return reply(id, { tools: TOOLS });
  if (method === "tools/call") {
    const result = await call(request, env, deps, serve, params);
    return result === null ? refuse(id, -32602, "Unknown tool or invalid arguments") : reply(id, result);
  }
  return refuse(id, -32601, "Method not found");
}
