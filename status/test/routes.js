import { readdirSync, readFileSync, existsSync } from "node:fs";

const ROOT = new URL("../../", import.meta.url);
const DATA = "data.gheymatapp.com";
const MAIL = "api.gheymatapp.com";

const read = (path) => readFileSync(new URL(path, ROOT), "utf8");
const all = (text, pattern) => [...text.matchAll(pattern)].map((match) => match[1]);

export function readSources() {
  const folders = readdirSync(ROOT).filter((name) => existsSync(new URL(`${name}/wrangler.toml`, ROOT)));
  return {
    spec: read("api-pro-worker/openapi.json"),
    paidApi: read("api-pro-worker/src/index.ts"),
    paidAccount: read("api-pro-worker/src/account.ts"),
    accountMail: read("account-mail/index.js"),
    wranglers: folders.map((name) => read(`${name}/wrangler.toml`)),
  };
}

export const specRoutes = (text) => Object.keys(JSON.parse(text).paths).map((path) => DATA + path);

export const paidApiRoutes = (text) => [
  ...all(text, /\bpath === "([^"]+)"/g).map((path) => `${DATA}/v1/${path}`),
  ...all(text, /\b(?:rest\[0\]|segments\[1\]|resource) === "([^"]+)"/g).map((name) => `${DATA}/v1/${name}/*`),
];

export const paidAccountRoutes = (text) => all(text, /\bcase "[A-Z]+ ([^"]+)"/g).map((path) => `${DATA}/v1/${path}`);

export function accountMailRoutes(text) {
  const table = /const ROUTES = \{([^}]*)\}/.exec(text)?.[1] ?? "";
  return all(table, /"(\/[^"]+)"/g).map((path) => MAIL + path);
}

export const wranglerRoutes = (text) =>
  all(text, /(?:pattern\s*=\s*|^route\s*=\s*|^routes\s*=\s*\[\s*|^\s*)"([a-z*][^"\s]*\.[a-z]+(?:\/[^"\s]*)?)"/gm).map((route) => route.replace(/^www\./, ""));

export function repoRoutes({ spec, paidApi, paidAccount, accountMail, wranglers }) {
  return [...new Set([
    ...specRoutes(spec),
    ...paidApiRoutes(paidApi),
    ...paidAccountRoutes(paidAccount),
    ...accountMailRoutes(accountMail),
    ...wranglers.flatMap(wranglerRoutes),
  ])];
}

export function listedRoutes({ services, internal }) {
  const shown = services.flatMap(({ endpoints }) => endpoints.map(({ url, path }) => new URL(url).host + path));
  return [...shown, ...internal.map(({ route }) => route)];
}

function covers(listed, route) {
  if (route.endsWith("/*") || !route.includes("/")) {
    const base = route.replace(/\/\*$/, "");
    return listed === base || listed.startsWith(`${base}/`);
  }
  return listed === route;
}

export const missingRoutes = (sources, list) =>
  repoRoutes(sources).filter((route) => !listedRoutes(list).some((listed) => covers(listed, route)));
