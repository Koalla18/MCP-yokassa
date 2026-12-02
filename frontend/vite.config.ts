import { defineConfig } from "vite";

export default defineConfig({
  server: {
    host: process.env.VITE_HOST ?? "127.0.0.1",
    allowedHosts: ["localhost", "127.0.0.1", "frontend"],
    proxy: {
      "/api": process.env.VITE_API_PROXY_TARGET ?? "http://127.0.0.1:8787",
    },
  },
});
