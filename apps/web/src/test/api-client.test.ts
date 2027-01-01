import { describe, expect, it } from "vitest";
import { VlsiApiClient, VlsiApiError } from "@vlsi-studio/api-client";
import { UserSchema, type Organization, type Project, type User } from "@vlsi-studio/shared-types";
import { z } from "zod";

const BASE_URL = "http://localhost:8000";

const SAMPLE_USER: User = {
  id: "11111111-1111-4111-8111-111111111111",
  email: "engineer@vlsi.studio",
  full_name: "Ada Lovelace",
  is_active: true,
  is_verified: true,
  last_login_at: "2026-12-31T06:00:00Z",
  created_at: "2026-01-01T00:00:00Z",
};

const SAMPLE_ORG: Organization = {
  id: "22222222-2222-4222-8222-222222222222",
  name: "Silicon Labs",
  slug: "silicon-labs",
  description: "Primary org",
  settings_json: {},
  my_role: "OWNER",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

const SAMPLE_PROJECT: Project = {
  id: "33333333-3333-4333-8333-333333333333",
  organization_id: SAMPLE_ORG.id,
  name: "RV32 Core",
  slug: "rv32-core",
  description: "RISC-V core",
  top_module: "rv32_top",
  default_pdk_id: null,
  visibility: "ORGANIZATION",
  settings_json: {},
  created_by: SAMPLE_USER.id,
  my_role: "OWNER",
  revision_count: 1,
  job_count: 0,
  archived_at: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

interface RecordedCall {
  url: string;
  path: string;
  method: string;
  credentials?: RequestCredentials;
  headers: Headers;
  body?: BodyInit | null;
}

interface InternalRequestClient {
  request: <T>(
    path: string,
    schema: z.ZodType<T, unknown>,
    init?: RequestInit,
    allowRefresh?: boolean,
  ) => Promise<T>;
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function unauthorizedResponse(message = "Access token expired"): Response {
  return jsonResponse(
    {
      error: {
        code: "UNAUTHORIZED",
        message,
        request_id: "req-401",
      },
    },
    401,
  );
}

function createDeferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function makeClient(
  handler: (call: RecordedCall, calls: RecordedCall[]) => Response | Promise<Response>,
) {
  const calls: RecordedCall[] = [];
  const fetchImpl: typeof fetch = (input, init) => {
    const url =
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const path = url.replace(`${BASE_URL}/api/v1`, "");
    const call: RecordedCall = {
      url,
      path,
      method: (init?.method ?? "GET").toUpperCase(),
      credentials: init?.credentials,
      headers: new Headers(init?.headers),
      body: init?.body,
    };
    calls.push(call);
    return Promise.resolve().then(() => handler(call, calls));
  };
  const client = new VlsiApiClient({ baseUrl: BASE_URL, fetchImpl });
  const callRequest = <T>(
    path: string,
    schema: z.ZodType<T, unknown>,
    init?: RequestInit,
    allowRefresh?: boolean,
  ) => (client as unknown as InternalRequestClient).request(path, schema, init, allowRefresh);

  return { client, calls, callRequest };
}

function countRefreshCalls(calls: RecordedCall[]): number {
  return calls.filter((c) => c.path.split(/[?#]/)[0] === "/auth/refresh").length;
}

describe("VlsiApiClient authentication refresh", () => {
  it("refreshes and retries /auth/me when the access cookie is expired", async () => {
    let accessValid = false;
    const { client, calls } = makeClient((call) => {
      if (call.path === "/auth/me") {
        return accessValid ? jsonResponse(SAMPLE_USER) : unauthorizedResponse();
      }
      if (call.path === "/auth/refresh") {
        accessValid = true;
        return new Response(null, { status: 204 });
      }
      throw new Error(`Unexpected call: ${call.method} ${call.path}`);
    });

    const user = await client.me();
    expect(user).toEqual(SAMPLE_USER);

    expect(calls.map((c) => `${c.method} ${c.path}`)).toEqual([
      "GET /auth/me",
      "POST /auth/refresh",
      "GET /auth/me",
    ]);

    const refreshCall = calls[1];
    expect(refreshCall?.credentials).toBe("include");
    expect(refreshCall?.headers.get("X-Requested-With")).toBe("VLSI-Studio");
    expect(calls[0]?.credentials).toBe("include");
    expect(calls[0]?.headers.get("X-Requested-With")).toBe("VLSI-Studio");
    expect(calls[2]?.credentials).toBe("include");
    expect(calls[2]?.headers.get("X-Requested-With")).toBe("VLSI-Studio");
  });

  it("refreshes once during AppShell bootstrap Promise.all([me, listOrganizations])", async () => {
    let accessValid = false;
    let initial401s = 0;
    const allInitial401s = createDeferred<void>();
    const refreshStarted = createDeferred<void>();
    const refreshGate = createDeferred<Response>();

    const { client, calls } = makeClient((call) => {
      if (call.path === "/auth/me") {
        if (accessValid) return jsonResponse(SAMPLE_USER);
        initial401s += 1;
        if (initial401s === 2) allInitial401s.resolve();
        return unauthorizedResponse();
      }
      if (call.path === "/organizations?page=1&page_size=50") {
        if (accessValid) {
          return jsonResponse({ items: [SAMPLE_ORG], total: 1, page: 1, page_size: 50 });
        }
        initial401s += 1;
        if (initial401s === 2) allInitial401s.resolve();
        return unauthorizedResponse();
      }
      if (call.path === "/auth/refresh") {
        refreshStarted.resolve();
        return refreshGate.promise;
      }
      throw new Error(`Unexpected call: ${call.method} ${call.path}`);
    });

    const bootstrapPromise = Promise.all([client.me(), client.listOrganizations(1, 50)]);

    await Promise.all([allInitial401s.promise, refreshStarted.promise]);

    accessValid = true;
    refreshGate.resolve(jsonResponse({ ok: true }, 200));

    const [me, orgPage] = await bootstrapPromise;
    expect(me).toEqual(SAMPLE_USER);
    expect(orgPage.items).toEqual([SAMPLE_ORG]);
    expect(countRefreshCalls(calls)).toBe(1);
    expect(calls.filter((c) => c.path === "/auth/me")).toHaveLength(2);
    expect(calls.filter((c) => c.path === "/organizations?page=1&page_size=50")).toHaveLength(2);
  });

  it("rejects bootstrap Promise.all with 401 VlsiApiError and refreshes once when refresh cookie is expired", async () => {
    const { client, calls } = makeClient((call) => {
      if (call.path === "/auth/me") {
        return unauthorizedResponse("Access expired");
      }
      if (call.path === "/organizations?page=1&page_size=50") {
        return unauthorizedResponse("Access expired");
      }
      if (call.path === "/auth/refresh") {
        return unauthorizedResponse("Refresh expired");
      }
      throw new Error(`Unexpected call: ${call.method} ${call.path}`);
    });

    const err = await Promise.all([client.me(), client.listOrganizations(1, 50)]).catch(
      (e: unknown) => e,
    );

    expect(err).toBeInstanceOf(VlsiApiError);
    expect((err as VlsiApiError).status).toBe(401);
    expect((err as VlsiApiError).code).toBe("UNAUTHORIZED");
    expect((err as VlsiApiError).requestId).toBe("req-401");
    expect(countRefreshCalls(calls)).toBe(1);
    expect(calls.filter((c) => c.path === "/auth/me")).toHaveLength(1);
    expect(calls.filter((c) => c.path === "/organizations?page=1&page_size=50")).toHaveLength(1);
  });

  it("throws 401 VlsiApiError without looping if retried /auth/me still returns 401 after refresh succeeds", async () => {
    const { client, calls } = makeClient((call) => {
      if (call.path === "/auth/me") {
        return unauthorizedResponse("Still unauthorized");
      }
      if (call.path === "/auth/refresh") {
        return new Response(null, { status: 204 });
      }
      throw new Error(`Unexpected call: ${call.method} ${call.path}`);
    });

    await expect(client.me()).rejects.toMatchObject({
      name: "VlsiApiError",
      status: 401,
      code: "UNAUTHORIZED",
      message: "Still unauthorized",
    });

    expect(calls.map((c) => `${c.method} ${c.path}`)).toEqual([
      "GET /auth/me",
      "POST /auth/refresh",
      "GET /auth/me",
    ]);
    expect(countRefreshCalls(calls)).toBe(1);
  });

  it("never triggers refresh on login, register, logout, refresh, or other /auth/* paths", async () => {
    const { client, calls, callRequest } = makeClient(() => unauthorizedResponse("Denied"));

    await expect(
      client.login({ email: SAMPLE_USER.email, password: "wrong-password" }),
    ).rejects.toMatchObject({ status: 401 });
    expect(countRefreshCalls(calls)).toBe(0);

    await expect(
      client.register({
        email: SAMPLE_USER.email,
        password: "wrong-password",
        full_name: SAMPLE_USER.full_name,
      }),
    ).rejects.toMatchObject({ status: 401 });
    expect(countRefreshCalls(calls)).toBe(0);

    await expect(client.logout()).rejects.toMatchObject({ status: 401 });
    expect(countRefreshCalls(calls)).toBe(0);

    await expect(callRequest("/auth/me/extra", UserSchema)).rejects.toMatchObject({ status: 401 });
    expect(countRefreshCalls(calls)).toBe(0);

    await expect(
      callRequest("/auth/login?next=/auth/me", UserSchema, { method: "POST" }),
    ).rejects.toMatchObject({ status: 401 });
    expect(countRefreshCalls(calls)).toBe(0);

    const beforeDirectRefresh = calls.length;
    await expect(
      callRequest("/auth/refresh", z.undefined(), { method: "POST" }),
    ).rejects.toMatchObject({ status: 401 });
    expect(calls.length - beforeDirectRefresh).toBe(1);

    // Double slashes and dot-segments must not bypass the /auth/* exclusion
    const beforeBypassChecks = countRefreshCalls(calls);
    await expect(callRequest("//auth/login", UserSchema, { method: "POST" })).rejects.toMatchObject(
      { status: 401 },
    );
    await expect(
      callRequest("/./auth/login", UserSchema, { method: "POST" }),
    ).rejects.toMatchObject({ status: 401 });
    expect(countRefreshCalls(calls) - beforeBypassChecks).toBe(0);
    const beforeDoubleSlashRefresh = calls.length;
    await expect(
      callRequest("//auth/refresh", z.undefined(), { method: "POST" }),
    ).rejects.toMatchObject({ status: 401 });
    expect(calls.length - beforeDoubleSlashRefresh).toBe(1);
  });

  it("throws original 401 VlsiApiError cleanly on refresh network rejection and synchronous throw", async () => {
    let refreshAttempt = 0;
    let accessValid = false;
    const calls: RecordedCall[] = [];

    const fetchImpl: typeof fetch = (input, init) => {
      const url =
        typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      const path = url.replace(`${BASE_URL}/api/v1`, "");
      calls.push({
        url,
        path,
        method: (init?.method ?? "GET").toUpperCase(),
        credentials: init?.credentials,
        headers: new Headers(init?.headers),
        body: init?.body,
      });

      if (path === "/auth/refresh") {
        refreshAttempt += 1;
        if (refreshAttempt === 1) {
          return Promise.reject(new TypeError("Network error"));
        }
        if (refreshAttempt === 2) {
          throw new TypeError("Synchronous fetch failure");
        }
        accessValid = true;
        return Promise.resolve(new Response(null, { status: 204 }));
      }
      if (path === "/auth/me") {
        return Promise.resolve(
          accessValid ? jsonResponse(SAMPLE_USER) : unauthorizedResponse("Expired token"),
        );
      }
      throw new Error(`Unexpected path: ${path}`);
    };

    const client = new VlsiApiClient({ baseUrl: BASE_URL, fetchImpl });

    await expect(client.me()).rejects.toMatchObject({
      name: "VlsiApiError",
      status: 401,
      message: "Expired token",
    });
    expect(countRefreshCalls(calls)).toBe(1);

    // Synchronous throw in fetchImpl must also fail cleanly without leaving refreshPromise stuck
    await expect(client.me()).rejects.toMatchObject({
      name: "VlsiApiError",
      status: 401,
      message: "Expired token",
    });
    expect(countRefreshCalls(calls)).toBe(2);

    // Subsequent call can still refresh normally
    await expect(client.me()).resolves.toEqual(SAMPLE_USER);
    expect(countRefreshCalls(calls)).toBe(3);
  });

  it("normalizes /auth/me with query strings, missing leading slash, and hash fragments", async () => {
    const cases = ["/auth/me?foo=1", "auth/me", "auth/me?foo=1", "/auth/me#section"];

    for (const rawPath of cases) {
      let accessValid = false;
      const expectedNormalized = rawPath.startsWith("/") ? rawPath : `/${rawPath}`;
      const { calls, callRequest } = makeClient((call) => {
        if (call.path === expectedNormalized) {
          return accessValid ? jsonResponse(SAMPLE_USER) : unauthorizedResponse();
        }
        if (call.path === "/auth/refresh") {
          accessValid = true;
          return new Response(null, { status: 204 });
        }
        throw new Error(`Unexpected call for ${rawPath}: ${call.method} ${call.path}`);
      });

      const user = await callRequest(rawPath, UserSchema);
      expect(user).toEqual(SAMPLE_USER);
      expect(calls.map((c) => `${c.method} ${c.path}`)).toEqual([
        `GET ${expectedNormalized}`,
        "POST /auth/refresh",
        `GET ${expectedNormalized}`,
      ]);
    }
  });

  it("deduplicates refresh across simultaneous 401s for me, listOrganizations, and listProjects", async () => {
    let accessValid = false;
    let initial401s = 0;
    const allInitial401s = createDeferred<void>();
    const refreshStarted = createDeferred<void>();
    const refreshGate = createDeferred<Response>();

    const { client, calls } = makeClient((call) => {
      if (call.path === "/auth/me") {
        if (accessValid) return jsonResponse(SAMPLE_USER);
        initial401s += 1;
        if (initial401s === 3) allInitial401s.resolve();
        return unauthorizedResponse();
      }
      if (call.path === "/organizations?page=1&page_size=50") {
        if (accessValid) {
          return jsonResponse({ items: [SAMPLE_ORG], total: 1, page: 1, page_size: 50 });
        }
        initial401s += 1;
        if (initial401s === 3) allInitial401s.resolve();
        return unauthorizedResponse();
      }
      if (call.path === "/projects?page=1&page_size=20") {
        if (accessValid) {
          return jsonResponse({ items: [SAMPLE_PROJECT], total: 1, page: 1, page_size: 20 });
        }
        initial401s += 1;
        if (initial401s === 3) allInitial401s.resolve();
        return unauthorizedResponse();
      }
      if (call.path === "/auth/refresh") {
        refreshStarted.resolve();
        return refreshGate.promise;
      }
      throw new Error(`Unexpected call: ${call.method} ${call.path}`);
    });

    const pending = Promise.all([
      client.me(),
      client.listOrganizations(1, 50),
      client.listProjects(),
    ]);

    await Promise.all([allInitial401s.promise, refreshStarted.promise]);

    accessValid = true;
    refreshGate.resolve(new Response(null, { status: 204 }));

    const [me, orgPage, projectPage] = await pending;
    expect(me).toEqual(SAMPLE_USER);
    expect(orgPage.items).toEqual([SAMPLE_ORG]);
    expect(projectPage.items).toEqual([SAMPLE_PROJECT]);
    expect(countRefreshCalls(calls)).toBe(1);
  });

  it("keeps subsequent normal login and logout behavior unchanged", async () => {
    const { client, calls } = makeClient((call) => {
      if (call.path === "/auth/login" && call.method === "POST") {
        return jsonResponse(SAMPLE_USER);
      }
      if (call.path === "/auth/logout" && call.method === "POST") {
        return new Response(null, { status: 204 });
      }
      throw new Error(`Unexpected call: ${call.method} ${call.path}`);
    });

    const user = await client.login({ email: SAMPLE_USER.email, password: "correct-password" });
    expect(user).toEqual(SAMPLE_USER);

    await expect(client.logout()).resolves.toBeUndefined();

    expect(calls).toHaveLength(2);
    expect(calls[0]?.method).toBe("POST");
    expect(calls[0]?.path).toBe("/auth/login");
    expect(calls[0]?.credentials).toBe("include");
    expect(calls[0]?.headers.get("X-Requested-With")).toBe("VLSI-Studio");
    expect(calls[0]?.headers.get("Content-Type")).toBe("application/json");

    expect(calls[1]?.method).toBe("POST");
    expect(calls[1]?.path).toBe("/auth/logout");
    expect(calls[1]?.credentials).toBe("include");
    expect(calls[1]?.headers.get("X-Requested-With")).toBe("VLSI-Studio");
    expect(calls[1]?.headers.get("Content-Type")).toBeNull();
    expect(countRefreshCalls(calls)).toBe(0);
  });

  it("does not retry a pre-logout request when logout() runs during an in-flight refresh", async () => {
    let meCalls = 0;
    const staleRefreshStarted = createDeferred<void>();
    const staleRefreshGate = createDeferred<Response>();

    const { client, calls } = makeClient((call) => {
      if (call.path === "/auth/me") {
        meCalls += 1;
        return unauthorizedResponse("Expired before logout");
      }
      if (call.path === "/auth/refresh") {
        staleRefreshStarted.resolve();
        return staleRefreshGate.promise;
      }
      if (call.path === "/auth/logout") {
        return new Response(null, { status: 204 });
      }
      throw new Error(`Unexpected call: ${call.method} ${call.path}`);
    });

    const preLogoutMe = client.me();
    await staleRefreshStarted.promise;

    await expect(client.logout()).resolves.toBeUndefined();

    // Even if the in-flight refresh responds 204 afterwards, the pre-logout request must not retry.
    staleRefreshGate.resolve(new Response(null, { status: 204 }));

    await expect(preLogoutMe).rejects.toMatchObject({
      name: "VlsiApiError",
      status: 401,
      code: "UNAUTHORIZED",
      message: "Expired before logout",
    });

    expect(meCalls).toBe(1);
    expect(countRefreshCalls(calls)).toBe(1);
    expect(calls.filter((c) => c.path === "/auth/logout")).toHaveLength(1);
  });

  it("starts a fresh refresh for a new session even if a pre-logout refresh is still pending", async () => {
    let refreshAttempt = 0;
    let accessValid = false;
    const staleRefreshStarted = createDeferred<void>();
    const staleRefreshGate = createDeferred<Response>();
    const newRefreshStarted = createDeferred<void>();

    const { client, calls } = makeClient((call) => {
      if (call.path === "/auth/me") {
        return accessValid ? jsonResponse(SAMPLE_USER) : unauthorizedResponse("Expired access");
      }
      if (call.path === "/auth/refresh") {
        refreshAttempt += 1;
        if (refreshAttempt === 1) {
          staleRefreshStarted.resolve();
          return staleRefreshGate.promise;
        }
        newRefreshStarted.resolve();
        accessValid = true;
        return new Response(null, { status: 204 });
      }
      if (call.path === "/auth/logout") {
        return new Response(null, { status: 204 });
      }
      if (call.path === "/auth/login") {
        return jsonResponse(SAMPLE_USER);
      }
      throw new Error(`Unexpected call: ${call.method} ${call.path}`);
    });

    const preLogoutMe = client.me();
    await staleRefreshStarted.promise;

    await client.logout();
    await expect(
      client.login({ email: SAMPLE_USER.email, password: "correct-password" }),
    ).resolves.toEqual(SAMPLE_USER);

    // Post-login request hits 401 while the stale pre-logout refresh has not settled yet.
    const postLoginMe = client.me();
    await newRefreshStarted.promise;
    await expect(postLoginMe).resolves.toEqual(SAMPLE_USER);

    // Settling the stale pre-logout refresh afterwards must not affect the new session.
    staleRefreshGate.resolve(new Response(null, { status: 204 }));
    await expect(preLogoutMe).rejects.toMatchObject({
      name: "VlsiApiError",
      status: 401,
    });
    expect(countRefreshCalls(calls)).toBe(2);
  });

  it("does not start refresh when logout() runs while the initial request is in flight", async () => {
    const meStarted = createDeferred<void>();
    const meGate = createDeferred<Response>();

    const { client, calls } = makeClient((call) => {
      if (call.path === "/auth/me") {
        meStarted.resolve();
        return meGate.promise;
      }
      if (call.path === "/auth/logout") {
        return new Response(null, { status: 204 });
      }
      throw new Error(`Unexpected call: ${call.method} ${call.path}`);
    });

    const preLogoutMe = client.me();
    await meStarted.promise;
    await client.logout();

    meGate.resolve(unauthorizedResponse("Stale 401"));

    await expect(preLogoutMe).rejects.toMatchObject({
      name: "VlsiApiError",
      status: 401,
      message: "Stale 401",
    });
    expect(countRefreshCalls(calls)).toBe(0);
    expect(calls.filter((c) => c.path === "/auth/me")).toHaveLength(1);
  });

  it("coalesces 3 simultaneous /auth/me 401s into strictly 1 POST /auth/refresh", async () => {
    let accessValid = false;
    let initial401s = 0;
    const allInitial401s = createDeferred<void>();
    const refreshStarted = createDeferred<void>();
    const refreshGate = createDeferred<Response>();

    const { client, calls } = makeClient((call) => {
      if (call.path === "/auth/me") {
        if (accessValid) return jsonResponse(SAMPLE_USER);
        initial401s += 1;
        if (initial401s === 3) allInitial401s.resolve();
        return unauthorizedResponse();
      }
      if (call.path === "/auth/refresh") {
        refreshStarted.resolve();
        return refreshGate.promise;
      }
      throw new Error(`Unexpected call: ${call.method} ${call.path}`);
    });

    const pending = Promise.all([client.me(), client.me(), client.me()]);
    await Promise.all([allInitial401s.promise, refreshStarted.promise]);

    accessValid = true;
    refreshGate.resolve(new Response(null, { status: 204 }));

    const users = await pending;
    expect(users).toEqual([SAMPLE_USER, SAMPLE_USER, SAMPLE_USER]);
    expect(countRefreshCalls(calls)).toBe(1);
    expect(calls.filter((c) => c.path === "/auth/me")).toHaveLength(6);
  });

  it("clears refreshPromise after a failed refresh so subsequent login and refresh succeed", async () => {
    let accessValid = false;
    let refreshAttempt = 0;

    const { client, calls } = makeClient((call) => {
      if (call.path === "/auth/me") {
        return accessValid ? jsonResponse(SAMPLE_USER) : unauthorizedResponse("Expired session");
      }
      if (call.path === "/auth/refresh") {
        refreshAttempt += 1;
        if (refreshAttempt === 1) {
          return unauthorizedResponse("Refresh revoked");
        }
        accessValid = true;
        return new Response(null, { status: 204 });
      }
      if (call.path === "/auth/login") {
        accessValid = true;
        return jsonResponse(SAMPLE_USER);
      }
      throw new Error(`Unexpected call: ${call.method} ${call.path}`);
    });

    await expect(client.me()).rejects.toMatchObject({
      name: "VlsiApiError",
      status: 401,
      message: "Expired session",
    });
    expect(countRefreshCalls(calls)).toBe(1);

    await expect(
      client.login({ email: SAMPLE_USER.email, password: "correct-password" }),
    ).resolves.toEqual(SAMPLE_USER);
    await expect(client.me()).resolves.toEqual(SAMPLE_USER);

    // Expire access again to verify refreshPromise was cleared and a new refresh runs normally.
    accessValid = false;
    await expect(client.me()).resolves.toEqual(SAMPLE_USER);
    expect(countRefreshCalls(calls)).toBe(2);
  });

  it("refreshes and retries fetchFileContent and fetchArtifactContent on 401 without looping", async () => {
    let accessValid = false;
    const { client, calls } = makeClient((call) => {
      if (call.path === "/files/file-1/download") {
        return accessValid
          ? new Response("module top; endmodule\n", {
              status: 200,
              headers: { "X-Content-SHA256": "deadbeef" },
            })
          : unauthorizedResponse();
      }
      if (call.path === "/artifacts/art-1/download") {
        return accessValid
          ? new Response('{"task":"manifest_digest"}', { status: 200 })
          : unauthorizedResponse();
      }
      if (call.path === "/auth/refresh") {
        accessValid = true;
        return new Response(null, { status: 204 });
      }
      throw new Error(`Unexpected call: ${call.method} ${call.path}`);
    });

    await expect(client.fetchFileContent("file-1")).resolves.toEqual({
      content: "module top; endmodule\n",
      sha256: "deadbeef",
    });
    accessValid = false;
    await expect(client.fetchArtifactContent("art-1")).resolves.toEqual({
      content: '{"task":"manifest_digest"}',
      sha256: null,
    });
    expect(countRefreshCalls(calls)).toBe(2);

    // When /auth/refresh also returns 401, no infinite retry loop occurs.
    const { client: failClient, calls: failCalls } = makeClient((call) => {
      if (call.path === "/files/file-2/download") return unauthorizedResponse("Expired");
      if (call.path === "/auth/refresh") return unauthorizedResponse("Refresh invalid");
      throw new Error(`Unexpected call: ${call.method} ${call.path}`);
    });
    await expect(failClient.fetchFileContent("file-2")).rejects.toMatchObject({
      name: "VlsiApiError",
      status: 401,
      message: "Expired",
    });
    expect(countRefreshCalls(failCalls)).toBe(1);
    expect(failCalls.filter((c) => c.path === "/files/file-2/download")).toHaveLength(1);
  });

  it("ignores in-flight refresh during fetchFileContent when logout() bumps authEpoch", async () => {
    const refreshStarted = createDeferred<void>();
    const refreshGate = createDeferred<Response>();

    const { client, calls } = makeClient((call) => {
      if (call.path === "/files/file-3/download") return unauthorizedResponse("Expired");
      if (call.path === "/auth/refresh") {
        refreshStarted.resolve();
        return refreshGate.promise;
      }
      if (call.path === "/auth/logout") return new Response(null, { status: 204 });
      throw new Error(`Unexpected call: ${call.method} ${call.path}`);
    });

    const downloadPromise = client.fetchFileContent("file-3");
    await refreshStarted.promise;
    await client.logout();
    refreshGate.resolve(new Response(null, { status: 204 }));

    await expect(downloadPromise).rejects.toMatchObject({ name: "VlsiApiError", status: 401 });
    expect(calls.filter((c) => c.path === "/files/file-3/download")).toHaveLength(1);
  });
});
