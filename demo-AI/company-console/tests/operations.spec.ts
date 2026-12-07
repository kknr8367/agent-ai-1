import { expect, test } from "@playwright/test";

const consoleBase = process.env.CLOUDOPS_CONSOLE_BASE;
const operator = process.env.CLOUDOPS_TEST_OPERATOR;
const viewer = process.env.CLOUDOPS_TEST_VIEWER;
const blocker = process.env.CLOUDOPS_TEST_BLOCKER;
if (!consoleBase || !operator || !viewer || !blocker) throw new Error("Run this suite via scripts/smoke-ui.py --browser.");

test.use({
  browserName: "chromium",
  launchOptions: { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined },
});

test("operator can sign in, navigate, and record a manual QA result", async ({ page }) => {
  await page.goto(`${consoleBase}/`);
  await page.getByLabel("Agent API token").fill(operator);
  await page.getByRole("button", { name: "Save token" }).click();
  await expect(page.getByRole("heading", { name: "Goal queue" })).toBeVisible();
  await page.getByRole("navigation", { name: "Company workspace" })
    .getByRole("link", { name: "Quality & operations" }).click();
  const manual = page.getByRole("article").filter({ has: page.getByRole("heading", { name: "Manual website checks" }) });
  await expect(manual.getByLabel("Product")).toContainText("Smoke");
  await manual.getByLabel("Full Git commit SHA").fill("b".repeat(40));
  await manual.getByLabel("Checklist item").selectOption("accessibility");
  await manual.getByLabel("Verdict").selectOption("pass");
  await manual.getByLabel("Observed evidence").fill("Browser automation verified this input and submission.");
  await manual.getByRole("button", { name: "Record result" }).click();
  const status = page.getByRole("status");
  await expect(status).toHaveText(/^Manual evidence saved · #\d+$/);
  const requestId = (await status.innerText()).split("#")[1];
  const entry = page.locator("summary").filter({ hasText: new RegExp(`^#${requestId} · Manual QA · completed$`) });
  await entry.click();
  await expect(page.getByText("Browser automation verified this input and submission.")).toBeVisible();
});

test("mobile agent navigation reaches product registry without page overflow", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`${consoleBase}/`);
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
  await page.getByRole("navigation", { name: "Company workspace" }).getByRole("link", { name: "Product registry" }).click();
  await expect(page.getByRole("heading", { name: "Managed products" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test("operator can configure and pause Autopilot on mobile", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`${consoleBase}/`);
  await page.getByLabel("Agent API token").fill(operator);
  await page.getByRole("button", { name: "Save token" }).click();
  await page.getByRole("navigation", { name: "Company workspace" })
    .getByRole("link", { name: "Autopilot & recovery" }).click();
  await expect(page.getByRole("heading", { name: "Autopilot & recovery" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Smoke" })).toBeVisible();
  const objective = "Improve onboarding verification";
  await page.getByLabel("Maintenance objective").fill(objective);
  await page.getByLabel("Minimum hours between cycles").fill("12");
  await page.getByRole("checkbox", { name: /Schedule future cycles/ }).check();
  await page.getByRole("button", { name: "Save Autopilot settings" }).click();
  await expect(page.getByRole("status")).toHaveText("Autopilot settings saved");
  await expect(page.getByText("Waiting for existing delivery")).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Maintenance objective")).toHaveValue(objective);
  await expect(page.getByLabel("Minimum hours between cycles")).toHaveValue("12");
  await page.getByRole("checkbox", { name: /Schedule future cycles/ }).uncheck();
  await page.getByRole("button", { name: "Save Autopilot settings" }).click();
  await expect(page.getByText("Paused", { exact: true })).toBeVisible();
  await expect(page.getByText("Dry run", { exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test("viewer can see production diagnostics but cannot submit operations", async ({ page }) => {
  await page.goto(`${consoleBase}/`);
  await page.getByLabel("Agent API token").fill(viewer);
  await page.getByRole("button", { name: "Save token" }).click();
  await page.getByRole("navigation", { name: "Company workspace" })
    .getByRole("link", { name: "Quality & operations" }).click();
  await expect(page.getByRole("heading", { name: "Production diagnostics" })).toBeVisible();
  await expect(page.getByText("Signed in as smoke-reviewer · viewer")).toBeVisible();
  await expect(page.getByText("Windows worker offline")).toBeVisible();
  await expect(page.getByRole("button", { name: "Record result" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Queue manual release" })).toBeDisabled();
  await page.getByRole("navigation", { name: "Company workspace" }).getByRole("link", { name: "Blockers & fixes" }).click();
  await expect(page.getByRole("button", { name: `Retry goal #${blocker}` })).toBeDisabled();
});

test("Mission Control shows measured activity and opens exact evidence before retry", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`${consoleBase}/`);
  await page.getByLabel("Agent API token").fill(operator);
  await page.getByRole("button", { name: "Save token" }).click();
  const chart = page.getByRole("region", { name: "Agent execution chart" });
  await expect(chart.getByText("2 completed", { exact: true })).toBeVisible();
  await expect(chart.getByText("1 failed", { exact: true })).toBeVisible();
  await chart.getByLabel("Activity range").selectOption("30");
  await chart.getByText("View daily counts").click();
  await expect(chart.getByRole("listitem")).toHaveCount(30);
  await expect(page.getByRole("region", { name: "Live agent status" }).getByText("No ready Windows worker")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.getByRole("navigation", { name: "Company workspace" }).getByRole("link", { name: "Blockers & fixes" }).click();
  await expect(page.getByRole("region", { name: "Blocked goals" }).getByText("Claude Code did not run (dry-run or unavailable).")).toBeVisible();
  await expect(page.getByText("Candidate published")).toBeVisible();
  await page.getByRole("link", { name: "Open report" }).click();
  await expect(page.locator("#goal-report").getByRole("heading", { name: "Recovery smoke goal" })).toBeVisible();
  await expect(page.locator("#goal-report").getByRole("button", { name: "Retry blocked goal" })).toBeEnabled();
  await page.getByRole("navigation", { name: "Company workspace" }).getByRole("link", { name: "Blockers & fixes" }).click();
  await page.getByRole("button", { name: `Retry goal #${blocker}` }).click();
  await expect(page.getByRole("status")).toContainText(`Goal #${blocker} is active again`);
  await expect(page.getByText("No blocked goals in this view.")).toBeVisible();
  await expect(page.getByText("Candidate published")).toBeVisible();
  await page.getByRole("link", { name: "Recovery smoke goal" }).click();
  await expect(page).toHaveURL(/#report-\d+$/);
  await expect(page.locator(`${new URL(page.url()).hash}[open]`)).toContainText("Git revision: cccccccccccc");
});
