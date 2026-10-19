import { type Browser, expect, type Locator, type Page, test } from "@playwright/test";

// `just e2e` runs the API with the fake model on e2e/fixtures/chat_script.json (one kb.search
// call, then this answer in 16 deltas), THREADHAVEN_FAKE_DELAY_S=0.25 and the sample knowledge
// base, so the answer streams for about four seconds: long enough to reload mid-run. The script
// is consumed in order by the one API process, so this file starts exactly one run.
const ANSWER =
  "Your lease renews on 1 March; the landlord sends notice sixty days before. See leases.md.";
const PASSWORD = "correct horse battery"; // the owner auth.locked.spec.ts creates
const RUN_TIMEOUT = { timeout: 20_000 };

test.describe.configure({ mode: "serial" });

let sender: Page; // sends the question and never reloads
let watcher: Page; // the same conversation in a second tab, reloaded mid-run

// Sets up the owner when this file runs alone, otherwise logs in as the owner from auth.
async function signIn(browser: Browser, baseURL: string | undefined): Promise<Page> {
  const context = await browser.newContext({ baseURL });
  const page = await context.newPage();
  await page.goto("/");
  await page.waitForURL(/\/(setup|login)$/);
  if (page.url().endsWith("/setup")) {
    await page.getByLabel("Display name").fill("Owner");
    await page.getByLabel("Password").fill(PASSWORD);
    await page.getByRole("button", { name: "Create account" }).click();
  } else {
    await page.getByLabel("Password").fill(PASSWORD);
    await page.getByRole("button", { name: "Log in" }).click();
  }
  await expect(page.getByRole("button", { name: "New conversation" })).toBeVisible();
  return page;
}

function timeline(page: Page): Locator {
  return page.getByRole("list", { name: "Run timeline" });
}

function toolRow(page: Page): Locator {
  return timeline(page).getByRole("listitem").filter({ hasText: "kb.search" });
}

function stateRow(page: Page, state: string): Locator {
  return timeline(page)
    .getByRole("listitem")
    .filter({ hasText: state })
    .filter({ hasNotText: "kb.search" });
}

function answer(page: Page): Locator {
  return page.getByRole("region", { name: "Answer" });
}

function sources(page: Page): Locator {
  return page.getByRole("list", { name: "Sources" });
}

test.beforeAll(async ({ browser, baseURL }) => {
  sender = await signIn(browser, baseURL);
  await sender.getByRole("button", { name: "New conversation" }).click();
  await expect(sender).toHaveURL(/\/c\/[^/]+$/);
  await expect(sender.getByLabel("Message")).toBeEnabled();

  // A second tab in the same session (same cookie), opened on the conversation before the run.
  watcher = await sender.context().newPage();
  await watcher.goto(new URL(sender.url()).pathname);
  await expect(watcher.getByLabel("Message")).toBeEnabled();
});

test.afterAll(async () => {
  await sender.context().close();
});

test("sending a question shows a running state and a kb.search tool row", async () => {
  await sender.getByLabel("Message").fill("When does my lease renew?");
  await sender.getByRole("button", { name: "Send" }).click();

  await expect(stateRow(sender, "running").first()).toBeVisible();
  await expect(sender.getByLabel("Message")).toBeDisabled();
  await expect(toolRow(sender)).toHaveCount(1);
  await expect(toolRow(sender)).toContainText("ok");
  // The answer is still streaming: the run has not completed yet.
  await expect(stateRow(sender, "completed")).toHaveCount(0);
});

test("reloading mid-run shows the same items and the run still live", async () => {
  await watcher.reload();

  await expect(stateRow(watcher, "running").first()).toBeVisible();
  await expect(toolRow(watcher)).toHaveCount(1);
  await expect(toolRow(watcher)).toContainText("ok");
  await expect(watcher.getByLabel("Message")).toBeDisabled();
});

test("both tabs show the answer once with a citation to leases.md", async () => {
  for (const page of [sender, watcher]) {
    await expect(answer(page)).toContainText(ANSWER, RUN_TIMEOUT);
    await expect(answer(page).getByText(ANSWER)).toHaveCount(1);
    await expect(sources(page).getByRole("listitem").filter({ hasText: "leases.md" })).toHaveCount(
      1,
    );
    await expect(stateRow(page, "completed").first()).toBeVisible();
    await expect(page.getByLabel("Message")).toBeEnabled();
  }

  const sent = await timeline(sender).getByRole("listitem").allInnerTexts();
  const reloaded = await timeline(watcher).getByRole("listitem").allInnerTexts();
  expect(reloaded).toEqual(sent);
  expect(sent.length).toBeGreaterThanOrEqual(3); // states and the tool row
});

test("the live region announces completion, not the answer's tokens", async () => {
  const announcer = sender.locator('[aria-live="polite"]');

  await expect(announcer).toHaveCount(1);
  await expect(announcer).toContainText("completed");
  await expect(announcer).not.toContainText("leases.md");
  await expect(announcer).not.toContainText("lease renews");
});
