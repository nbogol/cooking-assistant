import { readFileSync } from "node:fs";
import react from "@vitejs/plugin-react";
import JSON5 from "json5";
import { defineConfig } from "vite";

const file = new URL("../config/app-config.json5", import.meta.url);
const { server, web } = JSON5.parse(readFileSync(file, "utf8"));

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1", // plain "localhost" may listen on IPv6 only
    port: web.dev_port,
    strictPort: true,
    proxy: { "/api": `http://${server.host}:${server.port}` },
  },
});
