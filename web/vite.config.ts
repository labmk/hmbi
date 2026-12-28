import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import { resolve } from "path";

export default defineConfig({
  plugins: [vue()],
  // One build, two mounts (docs/architecture.md, "Mounting"): the server
  // substitutes the placeholder for the real BASE ("" standalone, "/hmbi"
  // mounted) in every served asset. Keep in step with web/src/base.ts.
  base: "/__HMBI_BASE__/static/",
  resolve: {
    alias: {
      "@": resolve(__dirname, "src"),
    },
  },
  build: {
    outDir: "dist",
    sourcemap: true,
    rollupOptions: {
      output: {
        manualChunks: undefined,
      },
    },
  },
  server: {
    port: 3000,
    proxy: {
      "/api": "http://localhost:8000",
    },
  },
});