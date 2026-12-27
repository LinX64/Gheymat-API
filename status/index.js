import { feedState, inDayWindow } from "../scheduler/index.js";
import list from "./endpoints.json" with { type: "json" };

const PUBLIC_URL = "https://gheymatapp.com/live/status.json";
const TIMEOUT_MS = 8000;
const DAY_MS = 86_400_000;
const DAYS_KEPT = 90;
const MAX_INCIDENTS = 50;
const GAP_MS = 15 * 60_000;
const TYPES = { json: /^application\/json\s*(;|$)/i, html: /^text\/html\s*(;|$)/i };
const FEED_RESULTS = { fresh: "ok", closed: "paused" };

const iso = (ms) => new Date(ms).toISOString();
const dayOf = (ms) => iso(ms).slice(0, 10);

async function attempt(endpoint, key, fetchFn) {
  const withKey = Boolean(endpoint.keyed && key);
  const expected = withKey ? 200 : endpoint.status;
  try {
    const response = await fetchFn(endpoint.url, {
      method: "GET",
      redirect: "manual",
      headers: { "user-agent": "gheymat-status", ...(withKey && { authorization: `Bearer ${key}` }) },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    const matches = response.status === expected && TYPES[endpoint.type].test(response.headers.get("content-type") ?? "");
    if (matches && expected === 200 && endpoint.type === "json") {
      const body = await response.json();
      return { result: Object.keys(body ?? {}).length ? "ok" : "bad", body };
    }
    await response.body?.cancel();
    if (matches) return { result: "ok" };
    const refused = endpoint.keyed && (withKey ? [401, 403, 429] : [429]).includes(response.status);
    return { result: refused ? "unknown" : "bad" };
  } catch {
    return { result: "bad" };
  }
}

async function probe(endpoint, key, fetchFn) {
  const first = await attempt(endpoint, key, fetchFn);
  return first.result === "bad" ? attempt(endpoint, key, fetchFn) : first;
}

function isOld({ maxAgeSeconds }, body, now) {
  const at = now / 1000;
  if (!maxAgeSeconds || !inDayWindow(at) || !inDayWindow(at - maxAgeSeconds)) return false;
  return !(at - Date.parse(body.updatedAt) / 1000 <= maxAgeSeconds);
}

async function check(endpoint, key, now, fetchFn) {
  if (!endpoint.feed) {
    const { result, body } = await probe(endpoint, key, fetchFn);
    return result === "ok" && isOld(endpoint, body, now) ? "bad" : result;
  }
  const state = await feedState({ FEED_STATUS_URL: endpoint.url }, now / 1000, async () => {
    const { result, body } = await probe(endpoint, key, fetchFn);
    return { ok: result === "ok", json: async () => body };
  });
  return FEED_RESULTS[state] ?? "bad";
}

export async function runChecks(key, now, fetchFn) {
  const results = {};
  await Promise.all(list.services.map(async ({ endpoints }) => {
    for (const endpoint of endpoints) results[endpoint.id] = await check(endpoint, key, now, fetchFn);
  }));
  return results;
}

export const emptyState = () => ({ checkedAt: null, since: null, endpoints: {}, days: {}, incidents: [] });

function nextEndpoint(previous, result, open, at, consecutive) {
  if (result === "ok") return { state: "operational", failedAt: null };
  if (result !== "bad") return { state: result, failedAt: null };
  if (open) return { state: "outage", failedAt: null };
  if (previous?.failedAt && consecutive) return { state: "outage", failedAt: previous.failedAt };
  return { state: consecutive && previous?.state === "operational" ? "operational" : "unknown", failedAt: iso(at) };
}

function addDay(days, results, at) {
  const count = (result) => results.filter((one) => one === result).length;
  const [ok, bad] = [count("ok"), count("bad")];
  const kept = days.filter(({ d }) => d >= dayOf(at - (DAYS_KEPT - 1) * DAY_MS));
  if (ok + bad === 0) return kept;
  const today = kept.find(({ d }) => d === dayOf(at)) ?? { d: dayOf(at), ok: 0, bad: 0 };
  return [...kept.filter((day) => day !== today), { ...today, ok: today.ok + ok, bad: today.bad + bad }];
}

function trimIncidents(incidents, at) {
  const open = incidents.filter(({ endedAt }) => !endedAt);
  const closed = incidents.filter(({ endedAt }) => endedAt && Date.parse(endedAt) >= at - DAYS_KEPT * DAY_MS);
  const newest = (a, b) => b.startedAt.localeCompare(a.startedAt);
  return [...open, ...closed.sort(newest)].slice(0, MAX_INCIDENTS).sort(newest);
}

export function record(state, results, at) {
  const last = state.checkedAt ? Date.parse(state.checkedAt) : 0;
  if (at <= last) return state;
  const next = { checkedAt: iso(at), since: state.since ?? dayOf(at), endpoints: {}, days: {}, incidents: [] };
  for (const service of list.services) {
    for (const { id } of service.endpoints) {
      const result = results[id] ?? "unknown";
      const past = state.incidents.filter(({ endpoint }) => endpoint === id);
      const open = past.find(({ endedAt }) => !endedAt);
      const endpoint = nextEndpoint(state.endpoints[id], result, open, at, at - last <= GAP_MS);
      const ended = result === "ok" || result === "paused" ? iso(at) : null;
      next.incidents.push(...past.map((incident) => (incident === open ? { ...open, endedAt: ended } : incident)));
      if (endpoint.state === "outage" && !open) {
        next.incidents.push({ service: service.id, endpoint: id, startedAt: endpoint.failedAt, endedAt: null });
      }
      next.endpoints[id] = endpoint;
    }
    next.days[service.id] = addDay(state.days[service.id] ?? [], service.endpoints.map(({ id }) => results[id]), at);
  }
  next.incidents = trimIncidents(next.incidents, at);
  return next;
}

function combine(states) {
  const checked = states.filter((state) => state !== "paused" && state !== "unknown");
  if (!checked.length) return "unknown";
  if (checked.every((state) => state === "outage")) return "outage";
  return checked.every((state) => state === "operational") ? "operational" : "degraded";
}

function serviceState(states) {
  if (states.every((state) => state === "paused")) return "paused";
  const state = combine(states);
  return state === "operational" && states.includes("unknown") ? "unknown" : state;
}

function uptime(days) {
  const ok = days.reduce((sum, day) => sum + day.ok, 0);
  const total = days.reduce((sum, day) => sum + day.ok + day.bad, 0);
  return total ? Math.floor((ok * 10_000) / total) / 100 : null;
}

export function view(state, now) {
  const current = state.checkedAt !== null && now - Date.parse(state.checkedAt) <= GAP_MS;
  const services = list.services.map(({ id, name, endpoints }) => {
    const shown = endpoints.map((endpoint) => ({
      id: endpoint.id,
      name: endpoint.name,
      method: endpoint.method,
      path: endpoint.path,
      state: (current && state.endpoints[endpoint.id]?.state) || "unknown",
    }));
    const states = shown.map((endpoint) => endpoint.state);
    const days = state.days[id] ?? [];
    return { id, name, state: serviceState(states), uptime: uptime(days), days, endpoints: shown };
  });
  return {
    checkedAt: state.checkedAt,
    since: state.since,
    state: combine(services.map((service) => service.state)),
    services,
    incidents: state.incidents,
  };
}

export class StatusLog {
  constructor(ctx) {
    this.storage = ctx.storage;
  }

  async fetch(request) {
    if (request.method !== "POST") return Response.json(view((await this.storage.get("state")) ?? emptyState(), Date.now()));
    const { results, at } = await request.json();
    const state = (await this.storage.get("state")) ?? emptyState();
    await this.storage.put("state", record(state, results, at));
    return new Response(null, { status: 204 });
  }
}

const log = (env) => env.STATUS.get(env.STATUS.idFromName("status"));

async function answer(env, ctx) {
  const headers = { "content-type": "application/json", "x-content-type-options": "nosniff" };
  const fresh = { headers: { ...headers, "cache-control": "public, max-age=60" } };
  const cached = await caches.default.match(PUBLIC_URL);
  if (cached) return new Response(cached.body, fresh);
  try {
    const stored = await log(env).fetch(PUBLIC_URL);
    if (!stored.ok) throw new Error(`status_${stored.status}`);
    const response = new Response(await stored.text(), fresh);
    ctx.waitUntil(caches.default.put(PUBLIC_URL, response.clone()));
    return response;
  } catch (error) {
    console.error("status_unavailable", error.message);
    return new Response("{}", { status: 503, headers: { ...headers, "cache-control": "no-store" } });
  }
}

export default {
  async fetch(request, env, ctx) {
    if (request.method !== "GET" && request.method !== "HEAD") return new Response(null, { status: 405, headers: { allow: "GET, HEAD" } });
    const response = await answer(env, ctx);
    return request.method === "HEAD" ? new Response(null, response) : response;
  },

  async scheduled(event, env) {
    const at = event.scheduledTime;
    const results = await runChecks(env.STATUS_API_KEY, at, fetch);
    console.log(JSON.stringify(results));
    const saved = await log(env).fetch(PUBLIC_URL, { method: "POST", body: JSON.stringify({ results, at }) });
    if (!saved.ok) throw new Error(`status_not_saved_${saved.status}`);
  },
};
