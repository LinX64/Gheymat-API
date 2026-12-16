const MAPPED = /^::ffff:(\d{1,3}(?:\.\d{1,3}){3})$/i;

export function ipBucket(ip: string): string {
  if (!ip.includes(":")) return ip;
  const mapped = MAPPED.exec(ip);
  if (mapped) return mapped[1];
  const [head, tail] = ip.toLowerCase().split("::");
  const front = head === "" ? [] : head.split(":");
  const back = tail === undefined || tail === "" ? [] : tail.split(":");
  const groups = [...front, ...Array(Math.max(0, 8 - front.length - back.length)).fill("0"), ...back];
  const prefix = groups.slice(0, 4).map((g) => Number.parseInt(g, 16));
  if (prefix.length < 4 || prefix.some((n) => !Number.isInteger(n))) return ip;
  return `${prefix.map((n) => n.toString(16)).join(":")}::/64`;
}
