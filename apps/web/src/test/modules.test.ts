import { describe, expect, it } from "vitest";
import { STUDIO_NAV_ITEMS, PLANNED_MODULE_MAP } from "@/lib/modules";
import { RoleSchema, JobStatusSchema } from "@vlsi-studio/shared-types";

describe("VLSI Studio navigation and shared schemas", () => {
  it("defines all 12 required navigation modules with honest M1 status", () => {
    expect(STUDIO_NAV_ITEMS).toHaveLength(12);
    const active = STUDIO_NAV_ITEMS.filter((i) => i.status === "active").map((i) => i.slug);
    expect(active).toEqual(["dashboard", "projects", "settings"]);
    expect(PLANNED_MODULE_MAP.size).toBe(9);
  });

  it("validates shared RBAC role and job lifecycle enums", () => {
    expect(RoleSchema.parse("OWNER")).toBe("OWNER");
    expect(RoleSchema.parse("VIEWER")).toBe("VIEWER");
    expect(JobStatusSchema.parse("QUEUED")).toBe("QUEUED");
    expect(JobStatusSchema.parse("TIMEOUT")).toBe("TIMEOUT");
    expect(() => RoleSchema.parse("SUPERADMIN")).toThrow();
  });
});
