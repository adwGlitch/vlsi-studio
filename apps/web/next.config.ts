import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  output:
    process.env.NEXT_OUTPUT_STANDALONE === "true" || process.platform !== "win32"
      ? "standalone"
      : undefined,
  transpilePackages: [
    "@vlsi-studio/ui",
    "@vlsi-studio/shared-types",
    "@vlsi-studio/api-client",
  ],
  async headers() {
    return [
      {
        source: "/(.*)",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
        ],
      },
    ];
  },
};

export default nextConfig;
