import { readdirSync, readFileSync, existsSync } from "node:fs";

const ROOT = new URL("../../", import.meta.url);
const DATA = "data.gheymatapp.com";
const MAIL = "api.gheymatapp.com";
const READ_FROM_CODE = [DATA, `${MAIL}/v1/account/*`];

const read = (path) => readFileSync(new URL(path, ROOT), "utf8");
const all = (text, pattern) => [...text.matchAll(pattern)].map((match) => match[1]);

export function readSources() {
  const folders = readdirSync(ROOT).filter((name) => existsSync(new URL(`${name}/wrangler.toml`, ROOT)));
  return {
    spec: read("api-pro-worker/openapi.json"),
    paidApi: read("api-pro-worker/src/index.ts"),
    paidAccount: read("api-pro-worker/src/account.ts"),
    twoStep: read("api-pro-worker/src/two-step.ts"),
    accountMail: read("account-mail/index.js"),
    wranglers: folders.map((name) => read(`${name}/wrangler.toml`)),
  };
}

export const specRoutes = (text) => Object.keys(JSON.parse(text).paths).map((path) => DATA + path);

const prefixRoutes = (text) => all(text, /\bpath(?:name)?\.startsWith\("(?:\/v1\/)?([^"]+?)\/?"\)/g).map((path) => `${DATA}/v1/${path}/*`);

export const paidApiRoutes = (text) => [
  ...prefixRoutes(text),
  ...all(text, /\bpath === "([^"]+)"/g).map((path) => `${DATA}/v1/${path}`),
  ...all(text, /\b(?:rest\[0\]|segments\[1\]|resource) === "([^"]+)"/g).map((name) => `${DATA}/v1/${name}/*`),
];

export const paidAccountRoutes = (text) => [
  ...prefixRoutes(text),
  ...all(text, /\bcase "[A-Z]+ ([^"]+)"/g).map((path) => `${DATA}/v1/${path}`),
];

export const twoStepRoutes = (text) => all(text, /\baction === "([^"]+)"/g).map((action) => `${DATA}/v1/account/2fa/${action}`);

export function accountMailRoutes(text) {
  const table = /const ROUTES = \{([^}]*)\}/.exec(text)?.[1] ?? "";
  return all(table, /"(\/[^"]+)"/g).map((path) => MAIL + path);
}

export const wranglerRoutes = (text) =>
  all(text, /(?:pattern\s*=\s*|^route\s*=\s*|^routes\s*=\s*\[\s*|^\s*)["']([a-z*][^"'\s]*\.[a-z]+(?:\/[^"'\s]*)?)["']/gm).map((route) => route.replace(/^www\./, ""));

function codeRoutes({ spec, paidApi, paidAccount, twoStep, accountMail }) {
  return [
    ...specRoutes(spec),
    ...paidApiRoutes(paidApi),
    ...paidAccountRoutes(paidAccount),
    ...twoStepRoutes(twoStep),
    ...accountMailRoutes(accountMail),
  ];
}

export function listedRoutes({ services, internal }) {
  const shown = services.flatMap(({ endpoints }) => endpoints.map(({ url, path }) => new URL(url).host + path));
  return [...shown, ...internal.map(({ route }) => route)];
}

function covers(listed, route) {
  if (route.endsWith("/*")) {
    const base = route.slice(0, -2);
    return listed === base || listed.startsWith(`${base}/`);
  }
  return listed === route;
}

export function missingRoutes(sources, list) {
  const listed = listedRoutes(list);
  const known = [...listed, ...READ_FROM_CODE];
  return [...new Set([
    ...codeRoutes(sources).filter((route) => !listed.some((one) => covers(one, route))),
    ...sources.wranglers.flatMap(wranglerRoutes).filter((route) => !known.includes(route)),
  ])];
}
