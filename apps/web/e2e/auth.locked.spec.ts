import { expect, type Page, test } from "@playwright/test";

// One API with one fresh data dir serves the whole file, so the steps share state (the owner, the
// session cookie) and run in order on one page.
test.describe.configure({ mode: "serial" });

let page: Page;

test.beforeAll(async ({ browser, baseURL }) => {
  page = await browser.newPage({ baseURL });
});

test.afterAll(async () => {
  await page.close();
});

const PASSWORD = "correct horse battery";

test("first visit goes to setup, and after setup the list is empty", async () => {
  await page.goto("/");
  await expect(page).toHaveURL(/\/setup$/);

  await page.getByLabel("Display name").fill("Owner");
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Create account" }).click();

  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole("button", { name: "New conversation" })).toBeVisible();
  await expect(page.getByRole("listitem")).toHaveCount(0);
});

test("logout then login returns to the list", async () => {
  await page.goto("/");
  await page.getByRole("button", { name: "Log out" }).click();
  await expect(page).toHaveURL(/\/login$/);

  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();

  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole("button", { name: "New conversation" })).toBeVisible();
});

test("a wrong password shows Wrong password", async () => {
  await page.goto("/");
  await page.getByRole("button", { name: "Log out" }).click();
  await expect(page).toHaveURL(/\/login$/);

  await page.getByLabel("Password").fill("not the password");
  await page.getByRole("button", { name: "Log in" }).click();

  await expect(page.getByText("Wrong password")).toBeVisible();
  await expect(page).toHaveURL(/\/login$/);

  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page).toHaveURL(/\/$/);
});

test("New conversation adds a row", async () => {
  await page.goto("/");
  await expect(page.getByRole("listitem")).toHaveCount(0);

  await page.getByRole("button", { name: "New conversation" }).click();
  await expect(page).toHaveURL(/\/c\/[^/]+$/);

  await page.goto("/");
  await expect(page.getByRole("listitem")).toHaveCount(1);
});
