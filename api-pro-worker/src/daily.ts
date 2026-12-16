export interface DailyState {
  day: string;
  count: number;
}

export interface DailyResult {
  ok: boolean;
  remaining: number;
  limit: number;
}

export function applyDaily(prev: DailyState | undefined, day: string, limit: number): { next: DailyState; result: DailyResult } {
  const cur: DailyState = prev && prev.day === day ? prev : { day, count: 0 };
  if (cur.count >= limit) return { next: cur, result: { ok: false, remaining: 0, limit } };
  const next: DailyState = { day, count: cur.count + 1 };
  return { next, result: { ok: true, remaining: limit - next.count, limit } };
}

interface DailyRequest {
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
    const { next, result } = applyDaily(prev, body.day, body.limit);
    await this.state.storage.put("d", next);
    return Response.json(result);
  }
}

export async function callDaily(ns: DurableObjectNamespace, keyHash: string, day: string, limit: number): Promise<DailyResult> {
  const stub = ns.get(ns.idFromName(keyHash));
  const res = await stub.fetch("https://daily.internal/", {
    method: "POST",
    body: JSON.stringify({ day, limit } satisfies DailyRequest),
  });
  return (await res.json()) as DailyResult;
}
