import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    coverage: {
      include: ["src/**", "scripts/**"],
      reporter: ["text", "json-summary"],
      thresholds: { perFile: true, lines: 80 },
    },
  },
});
