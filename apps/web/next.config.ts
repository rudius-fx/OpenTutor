import type { NextConfig } from "next";
import path from "path";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000/api";

const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "X-XSS-Protection", value: "1; mode=block" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
  {
    key: "Content-Security-Policy",
    value: [
      "default-src 'self'",
      "script-src 'self' 'unsafe-eval' 'unsafe-inline'",
      "style-src 'self' 'unsafe-inline'",
      "img-src 'self' data: blob:",
      "font-src 'self' data:",
      `connect-src 'self' ${API_URL.replace(/\/api$/, "")}${process.env.NODE_ENV === "development" ? " http://localhost:* ws://localhost:*" : ""}`,
      "frame-ancestors 'none'",
    ].join("; "),
  },
];

const nextConfig: NextConfig = {
  // Build into a staging directory so a release can be prepared without
  // disturbing the .next that the running server is still serving from.
  // scripts/release.sh builds with NEXT_DIST_DIR=.next-new, then swaps.
  ...(process.env.NEXT_DIST_DIR ? { distDir: process.env.NEXT_DIST_DIR } : {}),
  ...(process.env.OPENTUTOR_PACKAGE === "1" ? {output: "standalone" as const} : {}),
  outputFileTracingRoot: path.join(__dirname, "..", ".."),
  turbopack: {
    root: path.join(__dirname, "..", ".."),
  },
  // Prevent Next.js from issuing 308 redirects for trailing slashes on /api/* paths.
  // Without this, POST /api/courses/ gets a 308 before the rewrite runs, and the
  // redirected request may expose the backend origin, which CSP connect-src blocks.
  skipTrailingSlashRedirect: true,
  // Next.js rewrites 默认 30s 代理超时，会导致概念抽取、批量组卷、大文件导入等长耗时 AI 接口在 30s 被掐断返回 500；
  // 提升至 10 分钟与 Nginx proxy_read_timeout 保持一致。
  experimental: {
    proxyTimeout: 600_000,
    optimizePackageImports: ["lucide-react", "radix-ui", "recharts"],
  },
  async headers() {
    return [
      {
        source: "/(.*)",
        headers: securityHeaders,
      },
    ];
  },
  async rewrites() {
    return {
      // beforeFiles ensures the API proxy runs before Next.js file matching
      // and trailing slash normalization, preventing 308 redirect races.
      beforeFiles: [
        {
          // FastAPI serves chat SSE on `/api/chat/` and responds with an
          // absolute 307 redirect if the trailing slash is lost. Handle chat
          // explicitly so the browser stays on the Next.js origin.
          source: "/api/chat",
          destination: `${API_URL}/chat/`,
        },
        {
          source: "/api/chat/",
          destination: `${API_URL}/chat/`,
        },
        {
          // FastAPI serves course listing/creation on `/api/courses/` and issues an
          // internal 307 redirect when Next.js strips the trailing slash via :path*.
          source: "/api/courses",
          destination: `${API_URL}/courses/`,
        },
        {
          source: "/api/courses/",
          destination: `${API_URL}/courses/`,
        },
        {
          // FastAPI serves goals and tasks list endpoints on trailing-slash paths;
          // keep trailing slashes explicit to avoid 307 redirects through Next.js.
          source: "/api/goals",
          destination: `${API_URL}/goals/`,
        },
        {
          source: "/api/goals/",
          destination: `${API_URL}/goals/`,
        },
        {
          source: "/api/tasks",
          destination: `${API_URL}/tasks/`,
        },
        {
          source: "/api/tasks/",
          destination: `${API_URL}/tasks/`,
        },
        {
          source: "/api/:path*",
          destination: `${API_URL}/:path*`,
        },
      ],
      afterFiles: [],
      fallback: [],
    };
  },
};

export default nextConfig;
