// vitest.config.ts
import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    // Node defines its own localStorage, which hides the one from jsdom
    poolOptions: { forks: { execArgv: ["--no-experimental-webstorage"] } },
    coverage: {
      reporter: ["text", "json", "html", "lcov"],
    },
  },
});
