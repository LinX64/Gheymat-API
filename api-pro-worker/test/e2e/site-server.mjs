import { createServer } from "node:http";
import { existsSync, readFileSync, statSync } from "node:fs";
import { extname, join, normalize, resolve as resolvePath } from "node:path";

const [rootArg, dataOrigin] = process.argv.slice(2);
const root = resolvePath(rootArg);
const port = Number(process.env.SITE_PORT || 8793);
const types = { ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png", ".webp": "image/webp", ".json": "application/json", ".woff2": "font/woff2", ".txt": "text/plain", ".xml": "application/xml" };

const headersFile = join(root, "_headers");
const globalBlock = existsSync(headersFile) ? readFileSync(headersFile, "utf8").split(/\n(?=\S)/)[0] : "";
const headers = {};
for (const line of globalBlock.split("\n").slice(1)) {
  const m = /^\s+([A-Za-z-]+):\s*(.+)$/.exec(line);
  if (!m || m[1] === "Strict-Transport-Security") continue;
  headers[m[1]] =
    m[1] === "Content-Security-Policy"
      ? m[2].replace("https://data.gheymatapp.com", dataOrigin).replace("; upgrade-insecure-requests", "")
      : m[2];
}

function resolve(pathname) {
  const clean = normalize(decodeURIComponent(pathname)).replace(/^(\.\.[/\\])+/, "");
  for (const candidate of [clean, `${clean}.html`, join(clean, "index.html")]) {
    const file = join(root, candidate);
    if (file.startsWith(root) && existsSync(file) && statSync(file).isFile()) return file;
  }
  return null;
}

createServer((req, res) => {
  const file = resolve(new URL(req.url, "http://x").pathname);
  if (!file) {
    res.writeHead(404, headers);
    return res.end("not found");
  }
  res.writeHead(200, { ...headers, "content-type": types[extname(file)] || "application/octet-stream" });
  res.end(readFileSync(file));
}).listen(port, "127.0.0.1", () => console.log(`site ${port}`));
