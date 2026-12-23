import type { NextConfig } from "next";

// 前端同源代理到后端（不使用 Nginx/Docker）：浏览器只访问前端端口，
// /api/v1/* 由 Next 服务器转发到本机后端，Cookie 同源、无需 CORS。
// BACKEND_ORIGIN 在 `next build` / `next dev` 时读取；默认 http://127.0.0.1:8000
const backendOrigin =
  process.env.BACKEND_ORIGIN?.replace(/\/$/, "") ?? "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  async rewrites() {
    return [
      {
        source: "/api/v1/:path*",
        destination: `${backendOrigin}/api/v1/:path*`,
      },
    ];
  },
};

export default nextConfig;
