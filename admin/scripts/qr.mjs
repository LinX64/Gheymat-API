import { spawnSync } from "node:child_process";

const QUIET = 3;
const DRAW = `
ObjC.import("AppKit");
ObjC.import("CoreImage");
const text = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
const filter = $.CIFilter.filterWithName("CIQRCodeGenerator");
filter.setValueForKey(text, "inputMessage");
filter.setValueForKey($("M"), "inputCorrectionLevel");
const map = $.NSBitmapImageRep.alloc.initWithCIImage(filter.outputImage);
const size = Number(map.pixelsWide);
const rows = [];
for (let y = 0; y < size; y++) {
  let row = "";
  for (let x = 0; x < size; x++) row += map.colorAtXY(x, y).brightnessComponent < 0.5 ? "1" : "0";
  rows.push(row);
}
rows.join("\\n");
`;

export function qr(text) {
  const drawn = spawnSync("/usr/bin/osascript", ["-l", "JavaScript", "-e", DRAW], { input: text, encoding: "utf8", timeout: 5000, killSignal: "SIGKILL" });
  const rows = drawn.status === 0 ? drawn.stdout.trim().split("\n") : [];
  if (rows.length < 21) return null;
  const blank = "0".repeat(rows.length + 2 * QUIET);
  const edge = Array(QUIET).fill(blank);
  const all = [...edge, ...rows.map((row) => "0".repeat(QUIET) + row + "0".repeat(QUIET)), ...edge];
  if (all.length % 2) all.push(blank);
  const lines = [];
  for (let y = 0; y < all.length; y += 2) {
    const cells = [...all[y]].map((top, x) => (top === "1" ? (all[y + 1][x] === "1" ? "█" : "▀") : all[y + 1][x] === "1" ? "▄" : " "));
    lines.push(`\u001b[38;5;16;48;5;231m${cells.join("")}\u001b[0m`);
  }
  return lines.join("\n");
}
