type Obj = Record<string, unknown>;

const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const str = (v: unknown): string | null => (typeof v === "string" ? v : null);

const ICON_HOST = "https://api.gheymatapp.com";
const ICON_PATH = /^\/icons\/flags\/1\/[a-z]{2}\.png$/;
const iconUrl = (v: unknown): string | null => (typeof v === "string" && ICON_PATH.test(v) ? `${ICON_HOST}${v}` : null);

export function isoFromIssued(issued: number): string {
  return new Date(issued * 1000).toISOString().replace(".000Z", "Z");
}

export function shapeRate(raw: unknown, updatedAt: string): Obj | null {
  if (!isObj(raw)) return null;
  const code = str(raw.code);
  if (code === null) return null;
  return {
    code,
    kind: str(raw.kind),
    unit: num(raw.unit),
    quote: str(raw.quote),
    buy: num(raw.buy),
    sell: num(raw.sell),
    price: num(raw.price),
    usdPrice: num(raw.usdPrice),
    tomanPrice: num(raw.tomanPrice),
    computed: raw.computed === true,
    en: str(raw.en),
    fa: str(raw.fa),
    icon: iconUrl(raw.icon),
    updatedAt,
  };
}

export function shapeRates(doc: unknown, updatedAt: string): Obj[] | null {
  if (!isObj(doc) || !Array.isArray(doc.rates)) return null;
  const out: Obj[] = [];
  for (const raw of doc.rates) {
    const rate = shapeRate(raw, updatedAt);
    if (rate) out.push(rate);
  }
  return out;
}

export function shapeHistory(code: string, doc: unknown, days: number): Obj | null {
  if (!isObj(doc) || !Array.isArray(doc.points)) return null;
  const points: Obj[] = [];
  for (const raw of doc.points) {
    if (!isObj(raw)) continue;
    const date = str(raw.date);
    const price = num(raw.price);
    if (date === null || price === null) continue;
    const point: Obj = { date, price };
    const buy = num(raw.buy);
    const sell = num(raw.sell);
    if (buy !== null) point.buy = buy;
    if (sell !== null) point.sell = sell;
    points.push(point);
  }
  const tail = points.slice(-days);
  return { code, days: tail.length, points: tail };
}

export function shapeForecast(code: string, doc: unknown): Obj | null {
  if (!isObj(doc) || !isObj(doc.basis)) return null;
  return {
    code,
    generatedAt: str(doc.generatedAt),
    basis: { date: str(doc.basis.date), price: num(doc.basis.price) },
    horizonDays: num(doc.horizonDays),
    target: str(doc.target),
    likely: num(doc.likely),
    low: num(doc.low),
    high: num(doc.high),
    coverage: num(doc.coverage),
  };
}
