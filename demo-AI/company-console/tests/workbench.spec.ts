import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";

const base = process.env.WORKBENCH_SMOKE_BASE;
const token = process.env.WORKBENCH_SMOKE_OPERATOR;
const viewer = process.env.WORKBENCH_SMOKE_VIEWER;
if (!base || !token || !viewer) throw new Error("Run via tests/workbench-smoke.py after npm run build.");
const api = `${base}/api/operator`;
const bearer = { authorization: `Bearer ${token}` };
test.use({ browserName: "chromium", launchOptions: { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined } });

test("proxy requires operator auth, honors viewers and does not expose arbitrary paths or methods", async ({ request }) => {
  expect((await request.get(`${api}/workbench/config`)).status()).toBe(401);
  expect((await request.get(`${api}/workbench/config`, { headers: { authorization: `Bearer ${viewer}` } })).status()).toBe(403);
  expect((await request.get(`${api}/operations/identity`, { headers: bearer })).status()).toBe(200);
  expect((await request.get(`${api}/bridge/work`, { headers: bearer })).status()).toBe(404);
  expect((await request.delete(`${api}/company/tick`, { headers: bearer })).status()).toBe(404);
  expect((await request.post(`${api}/session`, { headers: bearer })).status()).toBe(403);
  expect((await request.post(`${api}/session`, { headers: { ...bearer, "x-operator-console": "1", "sec-fetch-site": "cross-site" } })).status()).toBe(403);
  const session = await request.post(`${api}/session`, { headers: { ...bearer, "x-operator-console": "1" } });
  expect(session.status()).toBe(204);
  expect(session.headers()["set-cookie"]).toMatch(/httponly/i);
  expect(session.headers()["set-cookie"]).toMatch(/samesite=strict/i);
  expect(session.headers()["set-cookie"]).toMatch(/path=\/api\/operator/i);
  // The client's cookie jar is now populated: a browser navigation or cross-site request still has no access.
  expect((await request.get(`${api}/workbench/config`)).status()).toBe(401);
  expect((await request.get(`${api}/workbench/config`, { headers: { "x-operator-console": "1", "sec-fetch-site": "cross-site" } })).status()).toBe(401);
  expect((await request.get(`${api}/workbench/config`, { headers: { "x-operator-console": "1" } })).status()).toBe(200);
});

test("selected credentials, supplied and paginated private repos, error recovery and sourced answer", async ({ page, request }) => {
  const seed = async (data: object) => expect((await request.post(`${api}/workbench/credentials`, { headers: bearer, data })).status()).toBe(201);
  await seed({ label: "Unselected", kind: "provider", provider: "groq", value: "fixture-not-selected" });
  await seed({ label: "Research GitHub", kind: "github", value: "fixture-github" });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`${base}/workbench`);
  await page.getByLabel("Agent API token").fill(token!);
  await page.getByRole("button", { name: "Save token" }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  expect(await page.evaluate(() => [localStorage.getItem("agentToken"), sessionStorage.getItem("agentToken"), document.cookie])).toEqual([null, null, ""]);

  await page.getByLabel("Credential label").fill("Selected account");
  await page.getByLabel("Provider", { exact: true }).selectOption("openai");
  await page.getByLabel("Model (optional override)").fill("test-model");
  await page.getByLabel("Secret value").fill("fixture-selected");
  await page.getByRole("button", { name: "Save encrypted credential" }).click();
  await expect(page.getByText("Saved Selected account.")).toBeVisible();
  await expect(page.getByLabel("Secret value")).toHaveValue("");
  await page.getByRole("button", { name: "Verify Selected account" }).click();
  await expect(page.getByRole("status")).toContainText("Verified Selected account");
  await expect(page.getByRole("checkbox", { name: /Unselected/ })).not.toBeChecked();
  await expect(page.getByRole("checkbox", { name: /Selected account/ })).not.toBeChecked();
  await page.getByRole("checkbox", { name: /Selected account/ }).check();

  await page.getByLabel("Supply a repository").fill("https://github.com/team/public");
  await page.getByRole("button", { name: "Save repository" }).click();
  await page.getByRole("button", { name: "Include team/public" }).click();
  await page.getByRole("button", { name: "Browse GitHub connection" }).click();
  await page.getByLabel("GitHub connection", { exact: true }).selectOption({ label: "Research GitHub" });
  await page.getByRole("button", { name: "Load repositories" }).click();
  await expect(page.getByRole("button", { name: "Include team/one" })).toBeVisible();
  await page.getByRole("button", { name: "Next page" }).click();
  await page.getByRole("button", { name: "Include team/private" }).click();
  await page.getByRole("button", { name: "Previous page" }).click();
  await expect(page.getByRole("button", { name: "Include team/one" })).toBeVisible();
  await expect(page.getByLabel("Connection for team/private").locator("option:checked")).toHaveText("Research GitHub");
  await expect(page.getByLabel("Connection for team/public")).toHaveValue("");
  await page.getByLabel("Public webpage URL").fill("https://example.com/notes");
  await page.getByLabel("Question or goal").fill("Temporary failure");
  await page.getByRole("button", { name: "Generate answer" }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("Provider unavailable (fixture).");
  await page.getByLabel("Question or goal").fill("What did the release change?");
  await page.getByRole("button", { name: "Generate answer" }).click();
  const answer = page.getByRole("region", { name: "Evidence-based answer" });
  await expect(answer).toContainText("The release notes report an improvement [1].");
  await expect(answer).toContainText("openai / test-model");
  await expect(answer.getByRole("link")).toHaveCount(3);
  await expect(answer.getByRole("link", { name: "Release notes" })).toHaveAttribute("href", "https://example.com/notes");
  const [download] = await Promise.all([
    page.waitForEvent("download"), answer.getByRole("button", { name: "Download answer and sources" }).click(),
  ]);
  expect(download.suggestedFilename()).toBe("research-result.txt");
  const report = await readFile((await download.path())!, "utf8");
  expect(report).toContain("[3] team/private: https://github.com/team/private");
  expect(report).toContain("The release notes report an improvement [1].");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  const config = await request.get(`${api}/workbench/config`, { headers: bearer });
  expect(await config.text()).not.toContain("fixture-selected");
  await page.getByRole("button", { name: "Saved & company repositories" }).click();
  await page.getByRole("button", { name: "Forget team/public" }).click();
  await expect(page.getByLabel("Connection for team/public")).toHaveCount(0);
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "Delete Research GitHub" }).click();
  await expect(page.getByLabel("Connection for team/private")).toHaveCount(0);
  await page.getByLabel("Question or goal").fill("Summarize this URL.");
  await page.getByRole("button", { name: "Generate answer" }).click();
  await expect(answer.getByRole("link")).toHaveCount(1);
  await expect(answer.getByRole("heading", { name: "Summarize this URL." })).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByLabel("Agent API token")).toBeVisible();
  await expect(page.getByLabel("Credential label")).toHaveCount(0);
});

test("viewer can still navigate from authenticated Mission Control but cannot use the workbench", async ({ page }) => {
  await page.goto(`${base}/`);
  await page.getByLabel("Agent API token").fill(viewer!);
  await page.getByRole("button", { name: "Save token" }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  await page.getByRole("link", { name: "Open evidence workbench" }).click();
  await expect(page.getByText(/This key is read-only/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Generate answer" })).toHaveCount(0);
});

test("database check uses only the saved credential and displayed target", async ({ page }) => {
  await page.goto(`${base}/workbench`);
  await page.getByLabel("Agent API token").fill(token!);
  await page.getByRole("button", { name: "Save token" }).click();
  await page.getByLabel("Credential label").fill("Read-only database");
  await page.getByRole("combobox", { name: "Credential type" }).selectOption("password");
  await page.getByLabel("Secret value").fill("fixture-pg");
  await page.getByRole("button", { name: "Save encrypted credential" }).click();
  await expect(page.getByText("Saved Read-only database.")).toBeVisible();
  const prompt = page.waitForEvent("dialog");
  const click = page.getByRole("button", { name: "Test database connection" }).click();
  const dialog = await prompt;
  expect(dialog.message()).toContain("reader@fixture.example:5432/research");
  await dialog.accept(); await click;
  await expect(page.getByRole("status")).toContainText("Verified read-only SELECT 1 at reader@fixture.example:5432/research");
});
