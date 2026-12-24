import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    coverage: {
      include: ["src/**", "scripts/**"],
      reporter: ["text", "json-summary"],
      reportOnFailure: true,
      thresholds: { perFile: true, lines: 80, statements: 80 },
    },
  },
});
