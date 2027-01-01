import { resolve } from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// 开发时把接口转给本机服务端。changeOrigin 关掉、Origin 改成服务端自己的地址，才过得了它的跨站检查
const server = process.env.PINEJAY_SERVER ?? "http://127.0.0.1:8686";
const forward = { target: server, changeOrigin: true, headers: { origin: server } };

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": resolve(import.meta.dirname, "./src") } },
  server: { proxy: { "/api": forward, "/open": forward, "/relief": forward } },
  test: { include: ["src/**/*.test.ts"] }, // e2e/ 由 node --test 跑
  build: {
    target: "es2023",
    chunkSizeWarningLimit: 1200,
    rollupOptions: {
      input: {
        main: resolve(import.meta.dirname, "index.html"),
        share: resolve(import.meta.dirname, "share.html"),
      },
    },
  },
});
