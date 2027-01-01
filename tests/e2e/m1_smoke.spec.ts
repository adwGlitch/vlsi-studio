import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

const SHOT_DIR = process.env.E2E_SCREENSHOT_DIR || "";
const API_BASE = process.env.E2E_API_URL || "http://localhost:8000";

async function snap(page: Page, filename: string) {
  if (!SHOT_DIR) return;
  fs.mkdirSync(SHOT_DIR, { recursive: true });
  await page.screenshot({ path: path.join(SHOT_DIR, filename), fullPage: true });
}

async function assertNoHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth + 1,
  );
  expect(overflow).toBe(false);
}

test("M1 full E2E: auth, negative validation, upload, seal, job, logs, artifact checksum, RBAC, mobile", async ({
  page,
}) => {
  const ts = Date.now();
  const userAEmail = `e2e-owner-${ts}@example.com`;
  const userBEmail = `e2e-other-${ts}@example.com`;
  const password = "StrongPassword#2026";
  const unexpectedErrors: string[] = [];
  let allowAuthErrors = true; // initial redirect probes /auth/me -> 401

  page.on("console", (msg) => {
    if (msg.type() !== "error") return;
    const text = msg.text();
    if (allowAuthErrors && (text.includes("401") || text.includes("403") || text.includes("409"))) {
      return;
    }
    unexpectedErrors.push(text);
  });

  // 1. Unauthenticated redirect to /login
  await page.goto("/");
  await expect(page).toHaveURL(/\/login$/);
  await snap(page, "01-login.png");

  // 2. Negative test: invalid login shows error banner
  await page.getByLabel("Work Email").fill("nobody@example.com");
  await page.getByLabel("Password").fill("WrongPassword#123");
  await page.getByRole("button", { name: /^sign in$/i }).click();
  await expect(page.getByText(/invalid email or password/i)).toBeVisible();
  await expect(page).toHaveURL(/\/login$/);

  // 3. Register User A (also verify short password blocked by form constraint)
  await page.getByRole("link", { name: /create an account/i }).click();
  await expect(page).toHaveURL(/\/register$/);
  await page.getByLabel("Full Name").fill("Ada Lovelace");
  await page.getByLabel("Work Email").fill(userAEmail);
  await page.getByLabel(/Password/i).fill("short");
  const pwValid = await page
    .getByLabel(/Password/i)
    .evaluate((el: HTMLInputElement) => el.validity.valid);
  expect(pwValid).toBe(false);

  allowAuthErrors = false;
  await page.getByLabel(/Password/i).fill(password);
  await page.getByRole("button", { name: /create workspace/i }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByText(/Welcome back, Ada Lovelace/i)).toBeVisible();

  // Verify HTTP-only cookie approach (zero auth tokens in localStorage/sessionStorage/document.cookie)
  const clientStorage = await page.evaluate(() => ({
    ls: Object.keys(window.localStorage).join(" "),
    ss: Object.keys(window.sessionStorage).join(" "),
    ck: document.cookie,
  }));
  expect(clientStorage.ls).not.toMatch(/token|jwt|session|password/i);
  expect(clientStorage.ss).not.toMatch(/token|jwt|session|password/i);
  expect(clientStorage.ck).not.toMatch(/vlsi_access_token|vlsi_refresh_token/i);

  // 4. Logout session invalidation check + explicit login
  await page.getByRole("button", { name: /sign out/i }).click();
  await expect(page).toHaveURL(/\/login$/);
  allowAuthErrors = true;
  const meAfterLogout = await page.evaluate(async (base) => {
    const r = await fetch(`${base}/api/v1/auth/me`, { credentials: "include" });
    return r.status;
  }, API_BASE);
  expect(meAfterLogout).toBe(401);
  await page.goto("/");
  await expect(page).toHaveURL(/\/login$/);
  allowAuthErrors = false;

  await page.getByLabel("Work Email").fill(userAEmail);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: /^sign in$/i }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByText(/Welcome back, Ada Lovelace/i)).toBeVisible();
  await snap(page, "02-dashboard.png");

  // 5. Negative check: whitespace-only project name rejected
  await page.getByRole("button", { name: /new project/i }).click();
  const projDialog = page.getByRole("dialog", { name: "Create Digital ASIC Project" });
  await projDialog.getByPlaceholder("e.g. rv32i-core").fill("   ");
  await projDialog.getByRole("button", { name: /create project/i }).click();
  await expect(projDialog.getByText(/project name are required/i)).toBeVisible();

  // Create real project
  await projDialog.getByPlaceholder("e.g. rv32i-core").fill("RV32I Reference Core");
  await projDialog.getByPlaceholder("e.g. rv32i_top").fill("rv32i_top");
  await projDialog.getByRole("button", { name: /create project/i }).click();
  await expect(page.getByText("RV32I Reference Core").first()).toBeVisible();

  await page.getByRole("link", { name: "RV32I Reference Core" }).click();
  await expect(page).toHaveURL(/\/projects\/[0-9a-f-]+$/);
  const projectUrl = page.url();
  const projectId = projectUrl.split("/").pop()!;

  // 6. Create Revision
  await page.getByRole("button", { name: /new revision/i }).click();
  const revDialog = page.getByRole("dialog", { name: "Create Design Revision" });
  await revDialog.getByPlaceholder("e.g. rev-001-baseline").fill("rev-001-baseline");
  await revDialog.getByRole("button", { name: /create revision/i }).click();
  await expect(page.getByText("rev-001-baseline").first()).toBeVisible();

  // 7. Upload RTL file & inspect deterministically in Monaco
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
  await expect(page.locator(".monaco-editor").first()).toBeVisible({ timeout: 15_000 });
  await expect(page.locator(".view-lines").first()).toContainText("rv32i_top");

  const fileHref = await page
    .locator('a[href*="/files/"][href*="/download"]')
    .first()
    .getAttribute("href");
  const fileId = fileHref?.match(/\/files\/([0-9a-f-]+)\/download/)?.[1] || "";
  expect(fileId).toMatch(/^[0-9a-f-]{36}$/);

  // 8. Negative check: submitting job on OPEN revision rejected (409)
  allowAuthErrors = true;
  await page.getByRole("tab", { name: /jobs & live logs/i }).click();
  await page.getByRole("button", { name: /submit job/i }).click();
  await expect(page.getByText(/sealed before submitting/i)).toBeVisible();
  allowAuthErrors = false;
  await page.getByRole("tab", { name: /revisions & files/i }).click();

  // 9. Seal Revision
  page.once("dialog", (d) => d.accept());
  await page.getByRole("button", { name: /seal snapshot/i }).click();
  await expect(page.getByText("SEALED").first()).toBeVisible();
  await snap(page, "03-project-revisions-monaco.png");

  // 10. Submit Reference Job & verify live logs + status
  await page.getByRole("button", { name: /run reference job/i }).click();
  await expect(page.getByText("SUCCESS").first()).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("[QUEUED]").first()).toBeVisible();
  await expect(page.getByText("[STARTED]").first()).toBeVisible();
  await expect(page.getByText("[COMPLETED]").first()).toBeVisible();
  await expect(page.getByText("reference-report.json", { exact: true })).toBeVisible();
  await snap(page, "04-project-jobs-logs.png");

  // 11. Download Artifact & verify exact SHA-256 matches server X-Content-SHA256 header
  const artHref = await page
    .locator('a[href*="/artifacts/"][href*="/download"]')
    .first()
    .getAttribute("href");
  const artifactId = artHref?.match(/\/artifacts\/([0-9a-f-]+)\/download/)?.[1] || "";
  expect(artifactId).toMatch(/^[0-9a-f-]{36}$/);

  const headerSha = await page.evaluate(
    async ({ base, aid }) => {
      const r = await fetch(`${base}/api/v1/artifacts/${aid}/download`, {
        credentials: "include",
      });
      return r.headers.get("X-Content-SHA256");
    },
    { base: API_BASE, aid: artifactId },
  );

  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.locator('a[href*="/artifacts/"][href*="/download"]').first().click(),
  ]);
  const dlPath = await download.path();
  expect(dlPath).toBeTruthy();
  const content = fs.readFileSync(dlPath!);
  const parsed = JSON.parse(content.toString("utf-8")) as {
    task: string;
    job_id: string;
    file_count: number;
    total_lines: number;
  };
  expect(parsed.task).toBe("manifest_digest");
  expect(parsed.file_count).toBe(1);
  expect(parsed.total_lines).toBe(3);
  const sha = crypto.createHash("sha256").update(content).digest("hex");
  expect(sha).toBe(headerSha);

  // Open Inspect modal & verify Monaco JSON + SHA-256
  await page.getByRole("button", { name: "Inspect" }).first().click();
  const modal = page.getByRole("dialog", { name: "reference-report.json" });
  await expect(modal).toBeVisible();
  await expect(modal.getByText(new RegExp(sha, "i"))).toBeVisible();
  await expect(modal.locator(".view-lines").first()).toContainText("integrity_verified");
  await snap(page, "04b-artifact-inspect-modal.png");
  await page.keyboard.press("Escape");
  await expect(modal).toBeHidden();

  // 12. Settings & Planned Module honesty check + populated dashboard
  await page.goto("/settings");
  await expect(page.getByText(/HTTP-Only Cookie/i).first()).toBeVisible();
  await expect(page.getByText(/SkyWater SKY130 HD/i)).toBeVisible();
  await snap(page, "05-settings.png");

  await page.goto("/synthesis");
  await expect(page.getByText(/Planned · M2-M3/i)).toBeVisible();
  await expect(page.getByText(/Not Executed in M1/i)).toBeVisible();
  await snap(page, "06-synthesis-planned.png");

  await page.goto("/");
  await expect(page.getByText("RV32I Reference Core").first()).toBeVisible();
  await snap(page, "02b-dashboard-populated.png");

  // 13. Mobile viewport (390x844) responsive drawer & zero horizontal overflow checks
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await assertNoHorizontalOverflow(page);
  await snap(page, "07-mobile-dashboard.png");

  await page.getByRole("button", { name: "Open navigation" }).click();
  await expect(page.getByRole("link", { name: "Projects" }).first()).toBeVisible();
  await snap(page, "08-mobile-drawer.png");
  await page.getByRole("button", { name: "Close navigation" }).click();

  await page.goto(projectUrl);
  await assertNoHorizontalOverflow(page);
  await snap(page, "09-mobile-project.png");
  await page.goto("/settings");
  await assertNoHorizontalOverflow(page);
  await page.goto("/synthesis");
  await assertNoHorizontalOverflow(page);

  await page.setViewportSize({ width: 1280, height: 720 });

  // 14. Logout User A & Register User B -> verify cross-tenant 403 across project/file/artifact/job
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

  allowAuthErrors = true;
  const rbacStatuses = await page.evaluate(
    async ({ base, pid, fid, aid, jid }) => {
      const check = async (p: string) =>
        (await fetch(`${base}${p}`, { credentials: "include" })).status;
      return {
        project: await check(`/api/v1/projects/${pid}`),
        file: await check(`/api/v1/files/${fid}/download`),
        artifact: await check(`/api/v1/artifacts/${aid}/download`),
        job: await check(`/api/v1/jobs/${jid}`),
      };
    },
    { base: API_BASE, pid: projectId, fid: fileId, aid: artifactId, jid: parsed.job_id },
  );
  expect(rbacStatuses).toEqual({ project: 403, file: 403, artifact: 403, job: 403 });

  await page.goto(projectUrl);
  await expect(page.getByText(/Insufficient project permissions/i)).toBeVisible();
  await expect(page.getByText("RV32I Reference Core")).not.toBeVisible();
  allowAuthErrors = false;

  expect(unexpectedErrors).toEqual([]);
});
