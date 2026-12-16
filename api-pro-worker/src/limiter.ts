export interface Counter {
  count: number;
  resetAt: number;
}

export interface HitResult {
  ok: boolean;
  remaining: number;
  limit: number;
  resetAt: number;
}

export function applyHit(
  prev: Counter | undefined,
  now: number,
  limit: number,
  windowMs: number,
): { next: Counter; result: HitResult } {
  const cur: Counter = prev && now < prev.resetAt ? prev : { count: 0, resetAt: now + windowMs };
  if (cur.count >= limit) {
    return { next: cur, result: { ok: false, remaining: 0, limit, resetAt: cur.resetAt } };
  }
  const next: Counter = { count: cur.count + 1, resetAt: cur.resetAt };
  return { next, result: { ok: true, remaining: limit - next.count, limit, resetAt: next.resetAt } };
}

export function applyPeek(prev: Counter | undefined, now: number, limit: number): HitResult {
  const cur = prev && now < prev.resetAt ? prev : { count: 0, resetAt: now };
  return { ok: cur.count < limit, remaining: Math.max(0, limit - cur.count), limit, resetAt: cur.resetAt };
}

export function applyRelease(prev: Counter | undefined, now: number): Counter | undefined {
  if (!prev || now >= prev.resetAt || prev.count <= 0) return prev;
  return { count: prev.count - 1, resetAt: prev.resetAt };
}

interface LimiterRequest {
  op: "hit" | "peek" | "release";
  limit: number;
  windowMs: number;
}

export class RateLimiter {
  private state: DurableObjectState;
  private clock: () => number;

  constructor(state: DurableObjectState, _env?: unknown, clock: () => number = Date.now) {
    this.state = state;
    this.clock = clock;
  }

  async fetch(request: Request): Promise<Response> {
    const body = (await request.json()) as LimiterRequest;
    const now = this.clock();
    const prev = await this.state.storage.get<Counter>("c");
    if (body.op === "release") {
      const next = applyRelease(prev, now);
      if (next && next !== prev) await this.state.storage.put("c", next);
      return Response.json({ ok: true });
    }
    if (body.op === "peek") return Response.json(applyPeek(prev, now, body.limit));
    const { next, result } = applyHit(prev, now, body.limit, body.windowMs);
    await this.state.storage.put("c", next);
    await this.state.storage.setAlarm(next.resetAt);
    return Response.json(result);
  }

  async alarm(): Promise<void> {
    const prev = await this.state.storage.get<Counter>("c");
    if (!prev || this.clock() >= prev.resetAt) await this.state.storage.deleteAll();
  }
}

export async function callLimiter(
  ns: DurableObjectNamespace,
  name: string,
  op: "hit" | "peek" | "release",
  limit: number,
  windowMs: number,
): Promise<HitResult> {
  const stub = ns.get(ns.idFromName(name));
  const res = await stub.fetch("https://limiter.internal/", {
    method: "POST",
    body: JSON.stringify({ op, limit, windowMs } satisfies LimiterRequest),
  });
  return (await res.json()) as HitResult;
}
