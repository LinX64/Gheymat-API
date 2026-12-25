export interface Day {
  day: string;
  count: number;
}

export interface DailyState {
  day: string;
  count: number;
  total?: number;
  since?: string;
  days?: Day[];
}

export interface DailyResult {
  ok: boolean;
  remaining: number;
  limit: number;
}

export interface Usage {
  today: number;
  total: number;
  since: string;
  days: Day[];
}

const WINDOW_DAYS = 30;

export const CLEAR_AFTER_MS = 3_600_000;

function addDays(day: string, offset: number): string {
  return new Date(Date.parse(`${day}T00:00:00Z`) + offset * 86_400_000).toISOString().slice(0, 10);
}

function rolled(prev: DailyState | undefined, day: string): Required<DailyState> {
  if (!prev) return { day, count: 0, total: 0, since: day, days: [] };
  const base = {
    day: prev.day,
    count: prev.count,
    total: prev.total ?? prev.count,
    since: prev.since ?? prev.day,
    days: prev.days ?? [],
  };
  if (base.day >= day) return base;
  const days = base.count > 0 ? [...base.days, { day: base.day, count: base.count }] : base.days;
  return { day, count: 0, total: base.total, since: base.since, days: days.slice(-WINDOW_DAYS) };
}

function used(state: Required<DailyState>, lifetime: boolean): number {
  return lifetime ? state.total : state.count;
}

export function peekDaily(prev: DailyState | undefined, day: string, limit: number, lifetime = false): DailyResult {
  const n = used(rolled(prev, day), lifetime);
  return { ok: n < limit, remaining: Math.max(0, limit - n), limit };
}

export function applyDaily(
  prev: DailyState | undefined,
  day: string,
  limit: number,
  lifetime = false,
): { next: DailyState; result: DailyResult } {
  const cur = rolled(prev, day);
  const n = used(cur, lifetime);
  if (n >= limit) return { next: cur, result: { ok: false, remaining: 0, limit } };
  const next = { ...cur, count: cur.count + 1, total: cur.total + 1 };
  return { next, result: { ok: true, remaining: limit - n - 1, limit } };
}

export function usageOf(prev: DailyState | undefined, day: string): Usage {
  const cur = rolled(prev, day);
  const floor = addDays(day, -(WINDOW_DAYS - 1));
  let start = cur.since;
  if (floor > start) start = floor;
  const days: Day[] = [];
  for (let d = start; d <= day; d = addDays(d, 1)) {
    const count = d === day ? cur.count : (cur.days.find((entry) => entry.day === d)?.count ?? 0);
    days.push({ day: d, count });
  }
  return { today: cur.count, total: cur.total, since: cur.since, days };
}

interface DailyRequest {
  op: "hit" | "peek" | "read" | "clear";
  day?: string;
  limit?: number;
  lifetime?: boolean;
}

export class DailyCounter {
  private state: DurableObjectState;
  private tail: Promise<unknown> = Promise.resolve();

  constructor(state: DurableObjectState) {
    this.state = state;
  }

  async fetch(request: Request): Promise<Response> {
    const body = (await request.json()) as DailyRequest;
    const run = this.tail.then(() => this.apply(body));
    this.tail = run.catch(() => undefined);
    return run;
  }

  async alarm(): Promise<void> {
    await this.state.storage.deleteAll();
  }

  private async apply(body: DailyRequest): Promise<Response> {
    if (body.op === "clear") {
      await this.state.storage.setAlarm(Date.now() + CLEAR_AFTER_MS);
      return Response.json({ cleared: true });
    }
    const prev = await this.state.storage.get<DailyState>("d");
    const day = body.day ?? "";
    const limit = body.limit ?? 0;
    if (body.op === "read") return Response.json(usageOf(prev, day));
    if (body.op === "peek") return Response.json(peekDaily(prev, day, limit, body.lifetime === true));
    const { next, result } = applyDaily(prev, day, limit, body.lifetime === true);
    await this.state.storage.put("d", next);
    return Response.json(result);
  }
}

export async function callDaily(
  ns: DurableObjectNamespace,
  meter: string,
  op: "hit" | "peek",
  day: string,
  limit: number,
  lifetime = false,
): Promise<DailyResult> {
  const stub = ns.get(ns.idFromName(meter));
  const res = await stub.fetch("https://daily.internal/", {
    method: "POST",
    body: JSON.stringify({ op, day, limit, lifetime } satisfies DailyRequest),
  });
  return (await res.json()) as DailyResult;
}

export async function callUsage(ns: DurableObjectNamespace, meter: string, day: string): Promise<Usage> {
  const stub = ns.get(ns.idFromName(meter));
  const res = await stub.fetch("https://daily.internal/", {
    method: "POST",
    body: JSON.stringify({ op: "read", day } satisfies DailyRequest),
  });
  return (await res.json()) as Usage;
}

export async function clearUsage(ns: DurableObjectNamespace, meter: string): Promise<void> {
  const stub = ns.get(ns.idFromName(meter));
  const res = await stub.fetch("https://daily.internal/", { method: "POST", body: JSON.stringify({ op: "clear" } satisfies DailyRequest) });
  if (!res.ok) throw new Error("usage not cleared");
}
