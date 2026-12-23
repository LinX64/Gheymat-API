export interface DailyState {
  day: string;
  count: number;
}

export interface DailyResult {
  ok: boolean;
  remaining: number;
  limit: number;
}

function current(prev: DailyState | undefined, day: string): DailyState {
  return prev && prev.day >= day ? prev : { day, count: 0 };
}

export function peekDaily(prev: DailyState | undefined, day: string, limit: number): DailyResult {
  const { count } = current(prev, day);
  return { ok: count < limit, remaining: Math.max(0, limit - count), limit };
}

export function applyDaily(prev: DailyState | undefined, day: string, limit: number): { next: DailyState; result: DailyResult } {
  const cur = current(prev, day);
  if (cur.count >= limit) return { next: cur, result: { ok: false, remaining: 0, limit } };
  const next: DailyState = { day: cur.day, count: cur.count + 1 };
  return { next, result: { ok: true, remaining: limit - next.count, limit } };
}

interface DailyRequest {
  op: "hit" | "peek";
  day: string;
  limit: number;
}

export class DailyCounter {
  private state: DurableObjectState;

  constructor(state: DurableObjectState) {
    this.state = state;
  }

  async fetch(request: Request): Promise<Response> {
    const body = (await request.json()) as DailyRequest;
    const prev = await this.state.storage.get<DailyState>("d");
    if (body.op === "peek") return Response.json(peekDaily(prev, body.day, body.limit));
    const { next, result } = applyDaily(prev, body.day, body.limit);
    await this.state.storage.put("d", next);
    return Response.json(result);
  }
}

export async function callDaily(ns: DurableObjectNamespace, keyHash: string, op: "hit" | "peek", day: string, limit: number): Promise<DailyResult> {
  const stub = ns.get(ns.idFromName(keyHash));
  const res = await stub.fetch("https://daily.internal/", {
    method: "POST",
    body: JSON.stringify({ op, day, limit } satisfies DailyRequest),
  });
  return (await res.json()) as DailyResult;
}
