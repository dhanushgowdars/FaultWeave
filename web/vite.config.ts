import { defineConfig, type ProxyOptions } from "vite";
import react from "@vitejs/plugin-react";

const gateway = process.env.FAULTWEAVE_GATEWAY_URL ?? "http://127.0.0.1:18110";
const servicePorts = {
  authentication: 18111,
  transaction: 18112,
  payment: 18113,
  account: 18114,
  ledger: 18115,
};

const proxy: Record<string, ProxyOptions> = {
  "/api": { target: gateway, changeOrigin: true },
  "/health": { target: gateway, changeOrigin: true },
};
// The page asks each service directly whether it responds. Only this one route is opened.
for (const [name, port] of Object.entries(servicePorts)) {
  proxy[`^/service-health/${name}$`] = {
    target: `http://127.0.0.1:${port}`,
    changeOrigin: true,
    rewrite: () => "/health/ready",
  };
}

// Only this laptop can open the page. A busy port is an error, never a silent new address.
const local = { host: "127.0.0.1", port: 5173, strictPort: true, proxy };

export default defineConfig({ plugins: [react()], server: local, preview: local });
