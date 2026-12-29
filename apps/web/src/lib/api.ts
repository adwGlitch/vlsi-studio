"use client";

import { VlsiApiClient } from "@vlsi-studio/api-client";

const API_BASE =
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/+$/, "") || "http://localhost:8000";
const WS_BASE =
  process.env.NEXT_PUBLIC_WS_URL?.replace(/\/+$/, "") ||
  API_BASE.replace(/^http/i, "ws");

export const apiClient = new VlsiApiClient({
  baseUrl: API_BASE,
  wsBaseUrl: WS_BASE,
});
