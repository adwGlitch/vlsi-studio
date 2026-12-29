import { expect, test } from "@playwright/test";

test("M1 end-to-end: auth cookie flow, project, sealed revision, reference job, planned module", async ({
  page,
}) => {
  const uniqueEmail = `e2e-${Date.now()}@example.com`;

  await page.goto("/");
  await expect(page).toHaveURL(/\/login$/);

  await page.getByRole("link", { name: /create an account/i }).click();
  await expect(page).toHaveURL(/\/register$/);

  await page.getByLabel("Full Name").fill("Playwright Engineer");
  await page.getByLabel("Work Email").fill(uniqueEmail);
  await page.getByLabel(/Password/i).fill("StrongPass#2026");
  await page.getByRole("button", { name: /create workspace/i }).click();

  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByText(/Welcome back, Playwright Engineer/i)).toBeVisible();

  // Verify zero auth tokens are persisted in localStorage
  const storedKeys = await page.evaluate(() => Object.keys(window.localStorage));
  expect(storedKeys.join(" ")).not.toMatch(/token|jwt|session|password/i);

  // Create project
  await page.getByRole("button", { name: /new project/i }).click();
  await page.getByPlaceholder("e.g. rv32i-core").fill("E2E ALU Core");
  await page.getByPlaceholder("e.g. rv32i_top").fill("alu_top");
  await page.getByRole("button", { name: /create project/i }).click();
  await expect(page.getByText("E2E ALU Core")).toBeVisible();

  // Open project -> create revision -> seal -> run reference job
  await page.getByRole("link", { name: "E2E ALU Core" }).click();
  await page.getByRole("button", { name: /new revision/i }).click();
  await page.getByPlaceholder("e.g. rev-001-baseline").fill("rev-e2e-1");
  await page.getByRole("button", { name: /create revision/i }).click();
  await expect(page.getByText("rev-e2e-1")).toBeVisible();

  page.once("dialog", (d) => d.accept());
  await page.getByRole("button", { name: /seal snapshot/i }).click();
  await expect(page.getByText("SEALED")).toBeVisible();

  await page.getByRole("button", { name: /run reference job/i }).click();
  await expect(page.getByText("SUCCESS").first()).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText("reference-report.json")).toBeVisible();

  // Verify planned module honesty
  await page.goto("/synthesis");
  await expect(page.getByText(/Planned · M2-M3/i)).toBeVisible();
  await expect(page.getByText(/Not Executed in M1/i)).toBeVisible();
});
