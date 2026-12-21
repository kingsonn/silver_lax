import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const API_ORIGIN = process.env.API_ORIGIN || "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  optimizeDeps: { include: ["react", "react-dom/client", "@mediapipe/tasks-vision"] },
  server: {
    host: true,
    allowedHosts: true,
    proxy: {
      "/api": API_ORIGIN,
      "/chat": API_ORIGIN,
      "/shop": API_ORIGIN,
      "/cart": API_ORIGIN,
      "/img": API_ORIGIN,
      "/trace": API_ORIGIN,
      "/healthz": API_ORIGIN,
      "/ws": { target: API_ORIGIN.replace(/^http/, "ws"), ws: true },
    },
  },
  preview: { host: true, allowedHosts: true },
  build: { outDir: "dist", emptyOutDir: true },
});
