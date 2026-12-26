import { readFileSync, readdirSync } from "node:fs";
import { afterEach, describe, expect, it, vi } from "vitest";
import { handle } from "../src/index";
import spec from "../openapi.json";
import { FORECAST, HISTORY, LATEST, api, feedFetch, makeDeps, makeEnv, provision, stubFetch } from "./helpers";

afterEach(() => vi.unstubAllGlobals());

type Schema = Record<string, any>;

function resolve(schema: Schema): Schema {
  if (!schema.$ref) return schema;
  const path = (schema.$ref as string).replace("#/", "").split("/");
  return resolve(path.reduce((node: any, key) => node[key], spec));
}

function typeOk(type: string, value: unknown): boolean {
  if (type === "null") return value === null;
  if (type === "array") return Array.isArray(value);
  if (type === "object") return typeof value === "object" && value !== null && !Array.isArray(value);
  if (type === "integer") return Number.isInteger(value);
  return typeof value === type;
}

function validate(schemaIn: Schema, value: unknown, at = "$"): string[] {
  const schema = resolve(schemaIn);
  const types: string[] = schema.type === undefined ? [] : Array.isArray(schema.type) ? schema.type : [schema.type];
  if (types.length && !types.some((t) => typeOk(t, value))) return [`${at}: expected ${types.join("|")}`];
  const errors: string[] = [];
  if (schema.enum && !schema.enum.includes(value)) errors.push(`${at}: not in enum`);
  if (Array.isArray(value) && schema.items) for (const [i, v] of value.entries()) errors.push(...validate(schema.items, v, `${at}[${i}]`));
  if (typeOk("object", value)) {
    const record = value as Record<string, unknown>;
    const props: Schema = schema.properties ?? {};
    for (const key of schema.required ?? []) if (!(key in record)) errors.push(`${at}.${key}: missing`);
    for (const [key, v] of Object.entries(record)) {
      if (key in props) errors.push(...validate(props[key], v, `${at}.${key}`));
      else if (schema.additionalProperties === false) errors.push(`${at}.${key}: not in spec`);
    }
  }
  return errors;
}

const feed = () =>
  feedFetch({
    "v1/latest": { doc: LATEST },
    "v1/history/usd": { doc: HISTORY },
    "v1/ai/forecast/usd": { doc: FORECAST },
  });

async function call(path: string) {
  const env = makeEnv();
  stubFetch([feed()]);
  const { key } = await provision(env, "pro");
  return handle(api(path, key), env, makeDeps());
}

const operations = Object.entries(spec.paths).flatMap(([path, item]) =>
  Object.entries(item as Record<string, Schema>).map(([method, op]) => ({ path, method, op })),
);

const dataOperations = operations.filter((o) => !o.path.startsWith("/v1/account"));

const sources = readdirSync("src").map((f) => readFileSync(`src/${f}`, "utf8")).join("\n");

describe("openapi spec stays in sync with the Worker", () => {
  it("is OpenAPI 3.1 with the production server and bearer auth", () => {
    expect(spec.openapi).toBe("3.1.0");
    expect(spec.servers[0].url).toBe("https://data.gheymatapp.com");
    expect(spec.components.securitySchemes.bearerAuth).toMatchObject({ type: "http", scheme: "bearer" });
    expect(spec.security).toEqual([{ bearerAuth: [] }]);
  });

  it("documents the account routes with Firebase auth and no API key", () => {
    const account = operations.filter((o) => o.path.startsWith("/v1/account"));
    expect(account.map((o) => `${o.method.toUpperCase()} ${o.path}`).sort()).toEqual([
      "DELETE /v1/account",
      "GET /v1/account",
      "POST /v1/account/2fa/check",
      "POST /v1/account/2fa/confirm",
      "POST /v1/account/2fa/key",
      "POST /v1/account/2fa/off",
      "POST /v1/account/2fa/recover",
      "POST /v1/account/2fa/start",
      "POST /v1/account/billing",
      "POST /v1/account/key",
      "POST /v1/account/link",
      "POST /v1/account/trial",
      "PUT /v1/account/ips",
    ]);
    for (const o of account) expect([o.path, o.op.security]).toEqual([o.path, [{ firebaseAuth: [] }]]);
    expect(spec.components.securitySchemes.firebaseAuth).toMatchObject({ type: "http", scheme: "bearer" });
  });

  it("documents exactly the four public GET endpoints", () => {
    expect(dataOperations.map((o) => `${o.method.toUpperCase()} ${o.path}`).sort()).toEqual([
      "GET /v1/forecast/{code}",
      "GET /v1/history/{code}",
      "GET /v1/rates",
      "GET /v1/rates/{code}",
    ]);
  });

  it("every documented route is served and answers 200 with a body that validates", async () => {
    for (const { path, op } of dataOperations) {
      const res = await call(path.replace("{code}", "usd"));
      expect([path, res.status]).toEqual([path, 200]);
      const schema = op.responses["200"].content["application/json"].schema;
      expect([path, validate(schema, await res.json())]).toEqual([path, []]);
      for (const header of Object.keys(op.responses["200"].headers)) {
        expect([path, res.headers.has(header.toLowerCase())]).toEqual([path, true]);
      }
    }
  });

  it("every example in the spec validates against its own schema", () => {
    for (const { path, op } of operations) {
      for (const [status, response] of Object.entries<Schema>(op.responses)) {
        const content = resolve(response).content?.["application/json"];
        if (!content || content.example === undefined) continue;
        expect([path, status, validate(content.schema, content.example)]).toEqual([path, status, []]);
      }
    }
  });

  it("documents the history days parameter the Worker reads", () => {
    const days = spec.paths["/v1/history/{code}"].get.parameters.find((p: Schema) => p.name === "days");
    expect(days.schema).toMatchObject({ minimum: 1, maximum: 365, default: 30 });
    expect(sources).toContain("const MAX_DAYS = 365;");
    expect(sources).toContain("const DEFAULT_DAYS = 30;");
  });

  it("documents the key format the Worker enforces", () => {
    const pattern = /\^gdk_\[A-Za-z0-9_-\]\{43\}\$/;
    expect(spec.components.securitySchemes.bearerAuth.description).toMatch(pattern);
    expect(sources).toContain("/^gdk_[A-Za-z0-9_-]{43}$/");
  });

  it("every documented error code is emitted by the source", () => {
    const codes = new Set<string>();
    for (const response of Object.values<Schema>(spec.components.responses)) {
      for (const code of response.content["application/json"].schema.properties.error.enum) codes.add(code);
    }
    expect([...codes].sort()).toEqual(["daily_limit", "data_unavailable", "disabled_key", "invalid_key", "ip_not_allowed", "missing_key", "payload_too_large", "too_many_requests", "trial_exhausted", "unknown_code"]);
    for (const code of codes) expect([code, sources.includes(`"${code}"`)]).toEqual([code, true]);
  });

  it("every documented error status is what the Worker answers", async () => {
    const env = makeEnv();
    stubFetch([feed()]);
    const deps = makeDeps();
    const { key } = await provision(env, "starter");
    const cases: [string, string | undefined, number, string, string][] = [
      ["/v1/rates", undefined, 401, "Unauthorized", "missing_key"],
      ["/v1/rates", "gdk_nope", 401, "Unauthorized", "invalid_key"],
      ["/v1/rates/zzz", key, 404, "NotFound", "unknown_code"],
    ];
    for (const [path, k, status, name, code] of cases) {
      const res = await handle(api(path, k), env, deps);
      const body = await res.json();
      expect([res.status, body]).toEqual([status, { error: code }]);
      expect(validate(spec.components.responses[name as "NotFound"].content["application/json"].schema, body)).toEqual([]);
    }
    for (let i = 0; i < 3; i++) await handle(api("/v1/rates", key), env, deps);
    const limited = await handle(api("/v1/rates", key), env, deps);
    const body = await limited.json();
    expect(limited.status).toBe(429);
    expect(validate(spec.components.responses.TooManyRequests.content["application/json"].schema, body)).toEqual([]);
    for (const header of Object.keys(spec.components.responses.TooManyRequests.headers)) {
      expect([header, limited.headers.has(header.toLowerCase())]).toEqual([header, true]);
    }
  });
});

describe("GET /v1/openapi.json", () => {
  it("serves the spec without a key, cacheable, with CORS *", async () => {
    const res = await handle(api("/v1/openapi.json"), makeEnv({ ACCOUNTS: "on" }), makeDeps());
    expect(res.status).toBe(200);
    expect(res.headers.get("access-control-allow-origin")).toBe("*");
    expect(res.headers.get("cache-control")).toMatch(/^public, max-age=\d+/);
    expect(res.headers.get("content-type")).toContain("application/json");
    expect(await res.json()).toEqual(spec);
  });

  it("answers the CORS preflight and refuses other methods", async () => {
    const pre = await handle(api("/v1/openapi.json", undefined, { method: "OPTIONS" }), makeEnv(), makeDeps());
    expect([pre.status, pre.headers.get("access-control-allow-origin")]).toEqual([204, "*"]);
    const post = await handle(api("/v1/openapi.json", undefined, { method: "POST" }), makeEnv(), makeDeps());
    expect(post.status).toBe(405);
  });
});
