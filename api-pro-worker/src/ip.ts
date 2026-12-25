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

export const MAX_IP_ENTRIES = 10;
const V4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/;
const MIN_V4_PREFIX = 24;
const MIN_V6_PREFIX = 48;

export interface Address {
  family: 4 | 6;
  bytes: number[];
}

export interface Entry extends Address {
  prefix: number;
}

function ipv4Bytes(text: string): number[] | null {
  const match = V4.exec(text);
  if (!match) return null;
  const bytes = match.slice(1).map(Number);
  return bytes.every((b) => b <= 255) ? bytes : null;
}

function ipv6Bytes(text: string): number[] | null {
  let source = text.toLowerCase();
  const last = source.lastIndexOf(":");
  if (source.slice(last + 1).includes(".")) {
    const v4 = ipv4Bytes(source.slice(last + 1));
    if (!v4) return null;
    source = `${source.slice(0, last + 1)}${((v4[0] << 8) | v4[1]).toString(16)}:${((v4[2] << 8) | v4[3]).toString(16)}`;
  }
  const halves = source.split("::");
  if (halves.length > 2) return null;
  const head = halves[0] === "" ? [] : halves[0].split(":");
  const rest = halves.length === 2 && halves[1] !== "" ? halves[1].split(":") : [];
  const missing = 8 - head.length - rest.length;
  if (halves.length === 1 ? head.length !== 8 : missing < 1) return null;
  const groups = [...head, ...Array<string>(halves.length === 2 ? missing : 0).fill("0"), ...rest];
  const bytes: number[] = [];
  for (const group of groups) {
    if (!/^[0-9a-f]{1,4}$/.test(group)) return null;
    const value = Number.parseInt(group, 16);
    bytes.push(value >> 8, value & 0xff);
  }
  return bytes;
}

export function parseAddress(text: string): Address | null {
  if (!text.includes(":")) {
    const v4 = ipv4Bytes(text);
    return v4 ? { family: 4, bytes: v4 } : null;
  }
  const v6 = ipv6Bytes(text);
  if (!v6) return null;
  const mapped = v6.slice(0, 10).every((b) => b === 0) && v6[10] === 0xff && v6[11] === 0xff;
  return mapped ? { family: 4, bytes: v6.slice(12) } : { family: 6, bytes: v6 };
}

export function parseEntry(text: string): Entry | null {
  const [addressText, prefixText, extra] = text.split("/");
  if (extra !== undefined) return null;
  const address = parseAddress(addressText ?? "");
  if (!address) return null;
  const max = address.family === 4 ? 32 : 128;
  if (prefixText === undefined) return { ...address, prefix: max };
  if (!/^\d{1,3}$/.test(prefixText)) return null;
  const prefix = Number(prefixText);
  const minimum = address.family === 4 ? MIN_V4_PREFIX : MIN_V6_PREFIX;
  return prefix >= minimum && prefix <= max ? { ...address, prefix } : null;
}

function formatV6(bytes: number[]): string {
  const groups = Array.from({ length: 8 }, (_, i) => ((bytes[2 * i] << 8) | bytes[2 * i + 1]).toString(16));
  let best = { start: -1, length: 0 };
  for (let i = 0; i < 8; ) {
    if (groups[i] !== "0") {
      i++;
      continue;
    }
    let j = i;
    while (j < 8 && groups[j] === "0") j++;
    if (j - i > best.length) best = { start: i, length: j - i };
    i = j;
  }
  if (best.length < 2) return groups.join(":");
  return `${groups.slice(0, best.start).join(":")}::${groups.slice(best.start + best.length).join(":")}`;
}

export function formatEntry(entry: Entry): string {
  const address = entry.family === 4 ? entry.bytes.join(".") : formatV6(entry.bytes);
  const max = entry.family === 4 ? 32 : 128;
  return entry.prefix === max ? address : `${address}/${entry.prefix}`;
}

export function canonicalIps(value: unknown): string[] | null {
  if (!Array.isArray(value) || value.length > MAX_IP_ENTRIES) return null;
  const out = new Set<string>();
  for (const item of value) {
    if (typeof item !== "string") return null;
    const entry = parseEntry(item.trim());
    if (entry === null) return null;
    out.add(formatEntry(entry));
  }
  return [...out];
}

function matches(entry: Entry, address: Address): boolean {
  if (entry.family !== address.family) return false;
  for (let i = 0, bits = entry.prefix; bits > 0; i++, bits -= 8) {
    const mask = bits >= 8 ? 0xff : (0xff << (8 - bits)) & 0xff;
    if (((entry.bytes[i] ^ address.bytes[i]) & mask) !== 0) return false;
  }
  return true;
}

export function listAllows(list: string[], ip: string | null): boolean {
  if (list.length === 0) return true;
  const address = ip === null ? null : parseAddress(ip);
  if (address === null) return false;
  return list.some((text) => {
    const entry = parseEntry(text);
    return entry !== null && matches(entry, address);
  });
}
