import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwind from "@tailwindcss/vite";
import { fileURLToPath } from "node:url";
import { businessModuleInventory } from "./packages/harness-mode/build-boundary";
export default defineConfig({
  plugins: [
    react(),
    tailwind(),
    businessModuleInventory(fileURLToPath(new URL("./", import.meta.url))),
  ],
  root: fileURLToPath(new URL("./apps/web/src/harness-mode", import.meta.url)),
  base: "/console/",
  resolve: {
    alias: {
      "~": fileURLToPath(new URL("./apps/web/src", import.meta.url)),
    },
  },
  build: {
    outDir: fileURLToPath(new URL("./dist/web", import.meta.url)),
    emptyOutDir: true,
    sourcemap: false,
    assetsInlineLimit: 0,
    target: "es2022",
  },
  server: { host: "127.0.0.1", port: 5179, strictPort: true },
});
