import { act, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { json, SETUP_REQUIRED, stubApi } from "./test/harness.tsx";

// main.tsx mounts the app as a side effect of being imported, so every test imports a fresh copy.
async function importEntry(): Promise<void> {
  await act(async () => {
    await import("./main.tsx");
  });
}

describe("main entry", () => {
  beforeEach(() => {
    vi.resetModules();
  });

  afterEach(() => {
    document.body.replaceChildren();
    vi.unstubAllGlobals();
  });

  it("mounts the router into #root", async () => {
    stubApi({ ...SETUP_REQUIRED, "GET /api/v1/auth/me": () => json({}, 401) });
    const root = document.createElement("div");
    root.id = "root";
    document.body.append(root);

    await importEntry();

    expect(await screen.findByRole("heading", { name: "Create your account" })).toBeInTheDocument();
  });

  it("throws a clear error when #root is missing", async () => {
    await expect(importEntry()).rejects.toThrow("index.html is missing the #root element");
  });
});
