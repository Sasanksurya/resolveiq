/// <reference types="vitest/config" />
// Dev server for the ResolveIQ console.
//
// /v1/*                 -> gateway (the console's own calls; the JWT goes in the browser's request)
// /intake/complaints    -> gateway POST /v1/complaints, with X-API-Key added HERE.
// /intake/customers/N/complaints -> gateway GET /v1/customers/N/complaints ("My complaints"), same key.
//
// This file runs in Node, never in the browser. BANK_API_KEY is read from the repo's
// .env without a VITE_ prefix, so Vite never puts it in the bundle; a test scans dist/
// to prove it. The browser sends its own Idempotency-Key; one is added if missing.
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, "..", ""); // the repo root .env (dev server runs from frontend/)
  const gateway = `http://127.0.0.1:${env.GATEWAY_PORT || "8000"}`;
  const bankKey = env.BANK_API_KEY;

  return {
    plugins: [react(), tailwindcss()],
    server: {
      port: 5173,
      host: "127.0.0.1",
      proxy: {
        "/v1": { target: gateway, changeOrigin: true },
        "/intake/customers": {
          target: gateway,
          changeOrigin: true,
          rewrite: (path) => path.replace(/^\/intake\/customers\//, "/v1/customers/"),
          configure: (proxy) => {
            proxy.on("proxyReq", (proxyReq) => {
              proxyReq.removeHeader("x-api-key");
              if (bankKey) proxyReq.setHeader("x-api-key", bankKey);
            });
          },
        },
        "/intake/complaints": {
          target: gateway,
          changeOrigin: true,
          rewrite: () => "/v1/complaints",
          configure: (proxy) => {
            proxy.on("proxyReq", (proxyReq, req) => {
              proxyReq.removeHeader("x-api-key"); // never trust a key sent by the browser
              if (bankKey) proxyReq.setHeader("x-api-key", bankKey);
              if (!req.headers["idempotency-key"]) proxyReq.setHeader("idempotency-key", crypto.randomUUID());
            });
          },
        },
      },
    },
    test: {
      environment: "jsdom",
      globals: true,
      setupFiles: ["./src/test/setup.ts"],
    },
  };
});
