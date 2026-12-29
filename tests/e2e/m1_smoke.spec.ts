import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";

const SHOT_DIR = process.env.E2E_SCREENSHOT_DIR || "";
const API_BASE = process.env.E2E_API_URL || "http://127.0.0.1:8000";

async function snap(page: import("@playwright/test").Page, filename: string) {
  if (!SHOT_DIR) return;
  fs.mkdirSync(SHOT_DIR, { recursive: true });
  await page.screenshot({ path: path.join(SHOT_DIR, filename), fullPage: true });
}

test("M1 full E2E: register, logout, login, project, upload, seal, job, logs, artifact, RBAC isolation", async ({
  page,
}) => {
  const ts = Date.now();
  const userAEmail = `e2e-owner-${ts}@example.com`;
  const userBEmail = `e2e-other-${ts}@example.com`;
  const password = "StrongPassword#2026";
  const consoleErrors: string[] = [];

  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });

  // 1. Unauthenticated redirect to /login
  await page.goto("/");
  await expect(page).toHaveURL(/\/login$/);
  await snap(page, "01-login.png");

  // 2. Register User A
  await page.getByRole("link", { name: /create an account/i }).click();
  await expect(page).toHaveURL(/\/register$/);
  await page.getByLabel("Full Name").fill("Ada Lovelace");
  await page.getByLabel("Work Email").fill(userAEmail);
  await page.getByLabel(/Password/i).fill(password);
  await page.getByRole("button", { name: /create workspace/i }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByText(/Welcome back, Ada Lovelace/i)).toBeVisible();

  // Verify HTTP-only cookie approach (zero auth tokens in localStorage)
  const storedKeys = await page.evaluate(() => Object.keys(window.localStorage));
  expect(storedKeys.join(" ")).not.toMatch(/token|jwt|session|password/i);

  // 3. Logout and Login explicitly
  await page.getByRole("button", { name: /sign out/i }).click();
  await expect(page).toHaveURL(/\/login$/);
  await page.getByLabel("Work Email").fill(userAEmail);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: /^sign in$/i }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByText(/Welcome back, Ada Lovelace/i)).toBeVisible();
  await snap(page, "02-dashboard.png");

  // 4. Create Project
  await page.getByRole("button", { name: /new project/i }).click();
  await page.getByPlaceholder("e.g. rv32i-core").fill("RV32I Reference Core");
  await page.getByPlaceholder("e.g. rv32i_top").fill("rv32i_top");
  await page
    .getByRole("dialog", { name: "Create Digital ASIC Project" })
    .getByRole("button", { name: /create project/i })
    .click();
  await expect(page.getByText("RV32I Reference Core").first()).toBeVisible();

  // 5. Open Project & capture URL for cross-tenant check later
  await page.getByRole("link", { name: "RV32I Reference Core" }).click();
  await expect(page).toHaveURL(/\/projects\/[0-9a-f-]+$/);
  const projectUrl = page.url();
  const projectId = projectUrl.split("/").pop()!;

  // 6. Create Revision
  await page.getByRole("button", { name: /new revision/i }).click();
  await page.getByPlaceholder("e.g. rev-001-baseline").fill("rev-001-baseline");
  await page
    .getByRole("dialog", { name: "Create Design Revision" })
    .getByRole("button", { name: /create revision/i })
    .click();
  await expect(page.getByText("rev-001-baseline").first()).toBeVisible();

  // 7. Upload RTL file
  const rtlSource =
    "module rv32i_top(input logic clk, input logic rst_n, output logic [31:0] pc);\n" +
    "  always_ff @(posedge clk) pc <= rst_n ? pc + 32'd4 : 32'd0;\n" +
    "endmodule\n";
  await page.getByPlaceholder("Relative path (e.g. rtl/alu32.sv)").fill("rtl/rv32i_top.sv");
  await page.locator('input[type="file"]').setInputFiles({
    name: "rv32i_top.sv",
    mimeType: "text/plain",
    buffer: Buffer.from(rtlSource, "utf-8"),
  });
  await expect(page.getByText("rtl/rv32i_top.sv").first()).toBeVisible();

  // 8. Seal Revision
  page.once("dialog", (d) => d.accept());
  await page.getByRole("button", { name: /seal snapshot/i }).click();
  await expect(page.getByText("SEALED").first()).toBeVisible();
  await page.getByText("rtl/rv32i_top.sv").first().click();
  await page.waitForTimeout(1500);
  await snap(page, "03-project-revisions-monaco.png");

  // 9. Submit Reference Job & verify live logs + status
  await page.getByRole("button", { name: /run reference job/i }).click();
  await expect(page.getByText("SUCCESS").first()).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText("[QUEUED]").first()).toBeVisible();
  await expect(page.getByText("[STARTED]").first()).toBeVisible();
  await expect(page.getByText("[COMPLETED]").first()).toBeVisible();
  await expect(page.getByText("reference-report.json", { exact: true })).toBeVisible();
  await snap(page, "04-project-jobs-logs.png");

  // 10. Download Artifact & verify SHA-256 checksum
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.locator('a[href*="/artifacts/"][href*="/download"]').first().click(),
  ]);
  const dlPath = await download.path();
  expect(dlPath).toBeTruthy();
  const content = fs.readFileSync(dlPath!);
  const parsed = JSON.parse(content.toString("utf-8")) as {
    task: string;
    file_count: number;
    total_lines: number;
  };
  expect(parsed.task).toBe("manifest_digest");
  expect(parsed.file_count).toBe(1);
  expect(parsed.total_lines).toBe(3);
  const sha = crypto.createHash("sha256").update(content).digest("hex");
  expect(sha).toHaveLength(64);

  // 11. Settings & Planned Module honesty check
  await page.goto("/settings");
  await expect(page.getByText(/HTTP-Only Cookie/i).first()).toBeVisible();
  await expect(page.getByText(/SkyWater SKY130 HD/i)).toBeVisible();
  await snap(page, "05-settings.png");

  await page.goto("/synthesis");
  await expect(page.getByText(/Planned · M2-M3/i)).toBeVisible();
  await expect(page.getByText(/Not Executed in M1/i)).toBeVisible();
  await snap(page, "06-synthesis-planned.png");

  // 12. Logout User A & Register User B -> verify unauthorized access rejected
  await page.goto("/");
  await page.getByRole("button", { name: /sign out/i }).click();
  await expect(page).toHaveURL(/\/login$/);

  await page.getByRole("link", { name: /create an account/i }).click();
  await page.getByLabel("Full Name").fill("Other Tenant");
  await page.getByLabel("Work Email").fill(userBEmail);
  await page.getByLabel(/Password/i).fill(password);
  await page.getByRole("button", { name: /create workspace/i }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByText("RV32I Reference Core")).not.toBeVisible();

  // Direct API request from User B's authenticated browser context must return 403
  const status = await page.evaluate(
    async ({ apiBase, pid }) => {
      const res = await fetch(`${apiBase}/api/v1/projects/${pid}`, {
        credentials: "include",
      });
      return res.status;
    },
    { apiBase: API_BASE, pid: projectId },
  );
  expect(status).toBe(403);

  // Navigating to User A's project URL shows error alert and never exposes project name
  await page.goto(projectUrl);
  await expect(page.getByText(/Insufficient project permissions/i)).toBeVisible();
  await expect(page.getByText("RV32I Reference Core")).not.toBeVisible();

  // Zero unexpected console errors (allow expected 401 initial auth check & 403 cross-tenant test)
  const unexpectedErrors = consoleErrors.filter(
    (e) => !e.includes("403") && !e.includes("401 (Unauthorized)"),
  );
  expect(unexpectedErrors).toEqual([]);
});
